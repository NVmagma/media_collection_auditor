"""Run one scan at a time and manage the daily schedule and saved history."""
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime,timedelta,timezone
import os
import json
import re
from threading import Event,Lock
from uuid import uuid4
from time import monotonic
from app.scan_progress import observe,emit
from zoneinfo import ZoneInfo

from app.json_readonly_scan import _bool
from app.json_scan_control import admission_status, INTERVAL_SECONDS
from app.json_tracking_store import JsonTrackingStore
from app.json_worker_cycle import run_cycle,validate_policy
from app.failure_diagnostics import failure_details,clean_failure_details
from app.media_libraries import split_media_key


def enabled():
    return os.environ.get('AUDITOR_WORKER_MODE') == 'json_serialized'


def read_saved_settings():
    """Pause scans if settings are missing or damaged. Never fall back to live defaults."""
    from config_store import CONFIG_FILE
    from app.filesystem_paths import _open_directory
    from app.private_files import _local
    from app.json_validation import parse_unique_json
    try:
        parent=_open_directory(str(CONFIG_FILE.parent))
        try: raw=_local(parent,CONFIG_FILE.name)[0]
        finally: os.close(parent)
        if len(raw)>2*1024*1024: raise ValueError('Settings too large')
        saved=parse_unique_json(raw)
        if not isinstance(saved,dict): raise ValueError('Settings object required')
        return saved
    except Exception:
        raise ValueError('Stored settings could not be read; scans remain paused.') from None


def settings_snapshot():
    from config_store import DEFAULTS,KEYS,initial_environment,validate
    saved=read_saved_settings()
    try: selected={key:validate(key,str(value)) for key,value in saved.items() if key in KEYS}
    except Exception:
        raise ValueError('Stored settings are invalid; scans remain paused.') from None
    from app.deletion_policy import CONSENT_KEY
    from app.orphan_cleanup import CONSENT_KEY as ORPHAN_CONSENT
    from app.tv_season_deletion_policy import CONSENT_KEY as SEASON_CONSENT
    return {**DEFAULTS,**initial_environment(),**selected,CONSENT_KEY:saved.get(CONSENT_KEY),
            ORPHAN_CONSENT:saved.get(ORPHAN_CONSENT),SEASON_CONSENT:saved.get(SEASON_CONSENT)}


def schedule_now(settings,now=None):
    """The current time in the schedule's time zone."""
    zone=ZoneInfo(settings.get('DAILY_RUN_TIMEZONE') or settings.get('TZ') or 'UTC')
    return (now or datetime.now(timezone.utc)).astimezone(zone)


def next_daily(settings,now):
    if now.tzinfo is None: raise ValueError('Aware schedule clock required')
    raw=settings.get('DAILY_RUN_TIME') or '02:00'
    if not isinstance(raw,str) or not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]',raw):
        raise ValueError('Daily time must be HH:MM')
    zone=ZoneInfo(settings.get('DAILY_RUN_TIMEZONE') or settings.get('TZ') or 'UTC')
    hour,minute=map(int,raw.split(':')); day=now.astimezone(zone).date()
    for offset in range(370):
        candidate=datetime.combine(day+timedelta(days=offset),datetime.min.time()).replace(
            hour=hour,minute=minute,tzinfo=zone,fold=0)
        utc=candidate.astimezone(timezone.utc)
        # Skip nonexistent spring-forward local times; use only the first fall fold.
        if utc.astimezone(zone).replace(tzinfo=None) != candidate.replace(tzinfo=None): continue
        if utc > now.astimezone(timezone.utc): return utc
    raise ValueError('Future daily slot unavailable')


class JSONWorkerService:
    def __init__(self,*,clock=lambda:datetime.now(timezone.utc),execute=run_cycle,
                 load_settings=settings_snapshot,record=None,read_records=None):
        self.clock,self.execute,self.load_settings=clock,execute,load_settings
        self.record,self.read_records=record,read_records
        self.lock=Lock(); self.wake=Event(); self.running=False; self.queued=False; self.queued_settings=None
        self.progress=None; self.progress_started=None
        self.latest=None; self.records=[]; self.next_run=None; self.execution_blocked=False
        self.queued_preview=False

    def _observe_progress(self, value):
        with self.lock:
            if self.running:
                previous=self.progress or {}
                self.progress=deepcopy(value)
                if value.get('checked') is None:
                    self.progress['checked']=previous.get('checked')
                    self.progress['total']=previous.get('total')

    def progress_report(self):
        with self.lock:
            if not self.running or self.progress_started is None:
                return None
            return {**deepcopy(self.progress or {}),
                    'elapsed_seconds':max(0,int(monotonic()-self.progress_started)),
                    'scope':'current_process','freshness_verified':False}

    def gate(self,values):
        validate_policy(values)
        if _bool(values,'DRY_RUN','true'): return {'status':'ready','retry_after_seconds':0,'next_allowed_at':None}
        from app.protected_titles import ProtectionUnavailable, protected_pairs
        try: protected_pairs()
        except ProtectionUnavailable:  # A live scan must not guess at protection.
            return {'status':'review_required','retry_after_seconds':0,'next_allowed_at':None}
        with JsonTrackingStore(values.get('STATE_FILE','/app/logs/auditor_state.json')).session() as session:
            return admission_status(session.state,now=self.clock())

    def blocked_reason(self):
        """Which check is holding scans, as a fixed code. Read-only."""
        try:
            values,_=validate_policy(self.load_settings())
            dry=_bool(values,'DRY_RUN','true')
        except Exception: return 'settings'
        if not dry:
            from app.protected_titles import ProtectionUnavailable, protected_pairs
            try: protected_pairs()
            except ProtectionUnavailable: return 'protection_list'
        try:
            if self.gate(values)['status'] == 'review_required': return 'operation'
        except Exception: pass
        return 'unknown'

    def request(self,*,expected_dry_run=None,force_preview=False):
        with self.lock:
            if self.running or self.queued: return {'status':'busy'}
            try:
                values=deepcopy(self.load_settings())
                if not force_preview and expected_dry_run is not None and _bool(values,'DRY_RUN','true') is not expected_dry_run:
                    return {'status':'settings_changed'}
                # Forced preview must never require live admission and must never move/delete;
                # gate on a DRY_RUN copy, saved settings are left untouched.
                gate_values=deepcopy(values)
                if force_preview: gate_values['DRY_RUN']='true'
                gate=self.gate(gate_values)
            except Exception: return {'status':'review_required'}
            if gate['status'] != 'ready': return gate
            self.queued_settings=values; self.queued=True; self.queued_preview=bool(force_preview); self.wake.set()
            return {'status':'queued'}

    def report(self):
        with self.lock:
            latest=deepcopy(self.latest or {})
            if not latest and self.read_records:
                saved=[row for row in self.read_records(100) if row.get('worker_mode') == 'json_serialized']
                latest=deepcopy(saved[0]) if saved else {}
            try:
                values,limit=validate_policy(self.load_settings())
                dry=_bool(values,'DRY_RUN','true')
                if not self.running and not self.queued:
                    self.execution_blocked=self.gate(values)['status'] == 'review_required'
            except Exception:
                limit,dry=2,True
                values={}
                self.execution_blocked=True
            return dict(status='advisory_only',execution_mode='scheduled_preview' if dry else 'scheduled_live_moves',
                maximum_actions=limit,per_library_action_limit=5,minimum_live_scan_interval_seconds=INTERVAL_SECONDS,
                permanent_deletion_authorized=not dry and values.get('ALLOW_PERMANENT_DELETE')=='true',
                per_library_deletion_limit=1, deletions_completed=latest.get('deletions_completed'),running=self.running,queued=self.queued,rescuing=False,
                next_run=self.next_run.isoformat() if self.next_run else None,
                execution_blocked=self.execution_blocked,last_started=latest.get('started_at'),
                last_finished=None if self.running else latest.get('finished_at'),
                last_result=None if self.running else latest.get('result'),last_trigger=latest.get('trigger'),
                metadata_quarantines_completed=latest.get('metadata_quarantines_completed'),
                orphan_cleanup_enabled=values.get('ORPHAN_CLEANUP_ENABLED')=='true',
                moves_completed=latest.get('moves_completed'),moves_proposed=latest.get('moves_proposed'),
                discovery_changes=latest.get('discovery_changes'),dry_run=latest.get('dry_run'),
                result_basis=latest.get('result_basis'),state_revision=None,
                history_scope='persistent' if self.read_records else 'current_process',
                history_persistent=self.read_records is not None,worker_mode='json_serialized',
                storage_authority='json',freshness_verified=False)

    def history(self,limit=100):
        if type(limit) is not int or not 0 <= limit <= 100: raise ValueError('Bounded history required')
        if self.read_records:
            return [row for row in self.read_records(limit) if row.get('worker_mode') == 'json_serialized'][:limit]
        with self.lock: return deepcopy(list(reversed(self.records[-limit:]))) if limit else []

    def run_once(self,*,trigger):
        if trigger not in ('manual','scheduled'): raise ValueError('Known trigger required')
        with self.lock:
            if self.running: raise RuntimeError('A scan is already active')
            if trigger == 'manual' and not self.queued: raise RuntimeError('Manual request required')
            if trigger == 'scheduled' and self.queued: raise RuntimeError('Manual request already queued')
            queued_settings=deepcopy(self.queued_settings)
            self.queued_settings=None
            queued_preview=self.queued_preview
            self.queued_preview=False
            self.running=True; self.queued=False; self.wake.clear()
            self.progress_started=monotonic()
            self.progress=dict(phase='starting',label='Starting scan',checked=None,total=None,library=None)
            record=dict(id=uuid4().hex,trigger=trigger,started_at=self.clock().isoformat(),finished_at=None,
                result=None,worker_mode='json_serialized',freshness_verified=False,
                result_basis='worker_return',moves_completed=None,arr_completed=None,moves_proposed=None,
                discovery_changes=None,movies_processed=None,tv_processed=None)
            self.latest=deepcopy(record)
        result=None; values=None
        try:
            values=deepcopy(self.load_settings())
            if trigger=='manual' and values!=queued_settings:
                raise ValueError('Queued settings changed; request a fresh scan')
            if queued_preview:
                # Forced preview on a live install: inject DRY_RUN on a copy so _run_cycle takes
                # the rehearse_scan preview path; never move/delete; saved settings are not modified.
                values=deepcopy(values); values['DRY_RUN']='true'
            record['dry_run']=_bool(values,'DRY_RUN','true')
            with observe(self._observe_progress):
                result=self.execute(JsonTrackingStore(values.get('STATE_FILE','/app/logs/auditor_state.json')),
                    settings=values,trigger=trigger,now=self.clock())
                emit('saving')
            record['result']=result['result']
            if result['result']=='failed': record.update(clean_failure_details(result))
            record['result_basis']='worker_return' if result['result']=='completed' else 'blocked_or_uncertain'
            decisions=result.get('decisions',())
            decisions=[row if isinstance(row,dict) else asdict(row) for row in decisions]
            completed=result.get('completed_moves',())
            deleted=result.get('completed_deletions',())
            season_moves=result.get('completed_season_moves',())
            quarantined=result.get('completed_quarantines',())
            record.update(moves_completed=len(completed),deletions_completed=len(deleted),
                season_moves_completed=len(season_moves),
                season_deletions_completed=len(result.get('completed_season_deletions', ())),
                metadata_quarantines_completed=len(quarantined),quarantine_receipts=quarantined,
                deletions_proposed=sum(row['outcome']=='delete_proposed' for row in decisions),arr_completed=len(completed)+len(deleted),
                moves_proposed=sum(row['outcome']=='proposed' for row in decisions),
                discovery_changes=result.get('discovery_changes',result.get('clock_changes_applied')),
                scanned_titles=result.get('scanned_titles'),json_decisions=decisions,
                skipped_season_actions=list(result.get('skipped_season_actions', ()) or ()))
            sizes=result.get('deleted_sizes') or []
            record['freed_bytes']=sum(sizes) if all(type(size) is int for size in sizes) else None
            record['library_status']=_library_status(result.get('library_status'),result.get('inventory_issues'))
            record['title_details']=_title_details(decisions,completed,result.get('result'),result.get('uncertain_media_key'),deleted,quarantined)
            record['title_detail_pages']=[_title_details(decisions,completed,result.get('result'),result.get('uncertain_media_key'),deleted,quarantined,offset=offset) for offset in range(0,len(decisions),100)]
            with self.lock: self.execution_blocked=result.get('pending_operation_present') is True
        except Exception as error:
            record.update(result='failed',result_basis='blocked_or_uncertain',**failure_details(error,'worker'))
            with self.lock: self.execution_blocked=True
        finally:
            record['finished_at']=self.clock().isoformat()
            if record.get('result')=='failed':
                print('[JSON WORKER] Scan failure: '+json.dumps(clean_failure_details(record)),flush=True)
            try:
                if self.record: self.record(deepcopy(record))
            except Exception:
                record['history_write_failed']=True
                print('[JSON WORKER] History could not be saved; tracking and operation journal were retained.',flush=True)
            with self.lock:
                self.running=False; self.progress=None; self.progress_started=None; self.latest=deepcopy(record)
                self.records.append(deepcopy(record)); self.records=self.records[-100:]
        if isinstance(values,dict):
            try:
                from app.operational_notifications import NOTIFICATIONS
                if record['result']=='completed':
                    for event in ('scan_blocked_or_uncertain','operation_review_required','settings_review_required'):
                        NOTIFICATIONS.clear(event)
                    NOTIFICATIONS.summary(values,
                        moved=(record.get('moves_completed') or 0)+(record.get('season_moves_completed') or 0),
                        deleted=(record.get('deletions_completed') or 0)+(record.get('season_deletions_completed') or 0),
                        freed_bytes=record.get('freed_bytes'))
                else:
                    pending=isinstance(result,dict) and result.get('pending_operation_present') is True
                    NOTIFICATIONS.emit(values,'operation_review_required' if pending else 'scan_blocked_or_uncertain')
            except Exception:
                pass  # Sending an enabled notification must not change tracking or scan results.
        print('[JSON WORKER] Attempt result='+str(record['result'])+
            ' verified_moves='+str(record.get('moves_completed'))+
            ' outcome='+str(record.get('result_basis')),flush=True)
        return record


def _library_status(value,issues=None):
    """Keep only known per-library collection facts. Failure text must be short and plain."""
    import re
    from app.media_libraries import valid_library_name
    if not isinstance(value,(list,tuple)) or len(value)>16: return None
    rows=[]
    for item in value:
        if not isinstance(item,dict) or not valid_library_name(item.get('library')): return None
        row={'library':item['library']}
        for key in ('inventory_complete','jellyfin_complete','arr_complete'):
            row[key]=item.get(key) if type(item.get(key)) is bool else None
        count=item.get('titles')
        row['titles']=count if type(count) is int and 0<=count<=100000 else None
        for key in ('jellyfin_failure','arr_failure'):
            text=item.get(key)
            row[key]=text if isinstance(text,str) and re.fullmatch(r"[A-Za-z0-9_ .:,;()'-]{1,160}",text) else None
        row['inventory_issues']=[]
        rows.append(row)
    reasons={'unsupported_stage_entry','ambiguous_title_stage','inventory_limit_exceeded','stage_unavailable_or_changed'}
    for issue in issues if isinstance(issues,(list,tuple)) else ():
        target=next((row for row in rows if isinstance(issue,dict) and row['library']==issue.get('library')),None)
        if (target is not None and issue.get('stage') in ('Waiting','Holding','Keep','Removal')
                and issue.get('reason') in reasons and len(target['inventory_issues'])<8):
            names=[''.join('?' if ord(c)<32 or ord(c)==127 else c for c in name)
                for name in (issue.get('entries') if isinstance(issue.get('entries'),(list,tuple)) else ())
                if isinstance(name,str) and 0<len(name)<=255][:8]
            target['inventory_issues'].append({'stage':issue['stage'],'reason':issue['reason'],'entries':names})
    return rows


def _title_details(decisions,completed,result,uncertain=None,deleted=(),quarantined=(),*,offset=0):
    from app.scan_details import REASONS,project_details
    finished={(row['library'],row['media_key']) for row in completed}
    quarantine_keys={(row['library'],row['media_key']) for row in quarantined}
    deleted_keys={(row['library'],row['media_key']) for row in deleted}
    # Save every decision in private history. The page only shows a limited set at a time.
    ordered=sorted(decisions,key=lambda row:row['outcome'] not in ('proposed','delete_proposed','quarantine_proposed','capped'))
    items=[]
    for row in ordered[offset:offset+100]:
        outcome=('quarantined' if (row['library'],row['media_key']) in quarantine_keys else 'deleted' if (row['library'],row['media_key']) in deleted_keys else 'completed' if (row['library'],row['media_key']) in finished else
            'uncertain' if row['media_key']==uncertain else
            'not_attempted' if row['outcome'] in ('proposed','delete_proposed','quarantine_proposed') and result != 'completed' else
            'planned' if row['outcome'] in ('proposed','delete_proposed','quarantine_proposed') else row['outcome'])
        items.append(dict(library=row['library'],title=split_media_key(row['media_key'])[1],
            stage=row['stage'],destination=row['destination'],reason_code=row['reason'] if row['reason'] in REASONS else 'policy_review',outcome=outcome))
    details=project_details(dict(schema_version=1,total_records=len(decisions),items=items))
    if details: details['scope']='persistent'
    return details


SERVICE=JSONWorkerService()


def _alert_if_blocked():
    """Report an operation left over from before a restart without waiting for the next scan."""
    try:
        values=SERVICE.load_settings()
        if SERVICE.gate(values)['status']=='review_required':
            from app.operational_notifications import NOTIFICATIONS
            NOTIFICATIONS.emit(values,'operation_review_required')
    except Exception:
        pass  # Startup continues; the schedule loop reports configuration problems.


def _backup_after(record):
    """Scheduled scans and manual live scans check for a due backup; manual previews do not."""
    if record.get('trigger')=='scheduled' or record.get('dry_run') is False:
        _automatic_backup()


def _family_message(record):
    """Weekly Leaving Soon message. Never affects the scan result."""
    try:
        from app.leaving_soon_message import after_scheduled_scan
        values=SERVICE.load_settings()
        after_scheduled_scan(record,values,now=schedule_now(values,SERVICE.clock()))
    except Exception:
        print('[LEAVING SOON] The weekly message could not start.',flush=True)


def _automatic_backup():
    """After a scan has released the state lock. Never affects the scan result."""
    try:
        from app.auto_backup import run_if_due
        from app.operational_notifications import NOTIFICATIONS
        from config_store import CONFIG_FILE
        values=SERVICE.load_settings()
        run_if_due(values,state_file=values.get('STATE_FILE','/app/logs/auditor_state.json'),
                   config_file=CONFIG_FILE,notifications=NOTIFICATIONS)
    except Exception:
        print('[BACKUP] Automatic backup could not start.',flush=True)


def run_service(*,stop=None):
    from audit_history import append_history,read_history
    SERVICE.record=append_history; SERVICE.read_records=read_history
    stop=Event() if stop is None else stop
    target=None; signature=None; error_reported=False; values=None
    _alert_if_blocked()
    while not stop.is_set():
        try:
            values=SERVICE.load_settings(); now=SERVICE.clock()
            current=tuple(values.get(key) for key in ('DAILY_RUN_TIME','DAILY_RUN_TIMEZONE','TZ'))
            if target is None or current != signature: target=next_daily(values,now); signature=current
            with SERVICE.lock: SERVICE.next_run=target; queued=SERVICE.queued
            error_reported=False
            if queued:
                _backup_after(SERVICE.run_once(trigger='manual')); target=next_daily(SERVICE.load_settings(),SERVICE.clock())
            elif now >= target:
                if (now-target).total_seconds() <= 60:
                    record=SERVICE.run_once(trigger='scheduled')
                    _backup_after(record); _family_message(record)
                target=next_daily(SERVICE.load_settings(),SERVICE.clock())
        except Exception:
            with SERVICE.lock: SERVICE.execution_blocked=True
            if not error_reported:
                print('[JSON WORKER] Configuration or schedule requires review; no fallback worker selected.',flush=True)
                error_reported=True
                if isinstance(values,dict):  # Only the last settings that loaded can name a destination.
                    from app.operational_notifications import NOTIFICATIONS
                    NOTIFICATIONS.emit(values,'settings_review_required')
        SERVICE.wake.wait(1); SERVICE.wake.clear()
