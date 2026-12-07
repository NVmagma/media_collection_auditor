"""Send optional failure alerts without private media details or automatic retries."""
from datetime import datetime, timezone
import hashlib
from threading import Lock
from urllib.parse import urlsplit
import requests

_MESSAGES = {
    'scan_blocked_or_uncertain': 'An auditor scan was blocked or ended with an uncertain result. Review Scans and retained operation state before requesting another attempt.',
    'operation_review_required': 'An auditor operation or tracking problem is waiting for review, and scans are blocked until it is resolved. Open Operation review in the dashboard.',
    'backup_failed': 'The automatic auditor backup or its restore check failed. Open Backups to review. Active files were not changed.',
    'settings_review_required': 'Auditor settings need review. Open Settings and inspect the application or recovery status. No automatic restoration was performed.',
}
_TARGETS = (('discord','NOTIFY_DISCORD_WEBHOOK_URL'), ('ntfy','NOTIFY_NTFY_URL'), ('webhook','NOTIFY_WEBHOOK_URL'))


def _text(value):
    return value if isinstance(value,str) else ''


def _enabled(value):
    return _text(value).strip().lower() == 'true'


def _destination(value):
    if (not isinstance(value,str) or not 1 <= len(value) <= 4096
            or any(ord(c) <= 32 or ord(c) >= 127 for c in value) or '\\' in value):
        return False
    try:
        parsed=urlsplit(value)
        return (parsed.scheme in ('http','https') and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None
                and not parsed.fragment and '%' not in parsed.netloc
                and (parsed.port is None or 1 <= parsed.port <= 65535))
    except ValueError:
        return False


def _deliver(kind,url,token,payload):
    if not _destination(url) or len(token)>4096 or any(ord(c)<32 or ord(c)>=127 for c in token):
        return False
    options={'json':payload}
    if kind=='discord':
        options={'json':{'content':payload['message'],'allowed_mentions':{'parse':[]}}}
    elif kind=='ntfy':
        headers = {'Title': {'notification_test': 'Media Auditor notification test',
                             'scan_summary': 'Media Auditor scan summary'}.get(
                                 payload.get('event'), 'Media Auditor needs review')}
        if token:headers['Authorization']='Bearer '+token
        options={'data':payload['message'].encode('utf-8'),'headers':headers}
    # Do not inherit proxies, follow redirects with credentials, or retry requests.
    with requests.Session() as client:
        client.trust_env=False
        with client.post(url,timeout=(2,3),allow_redirects=False,**options) as response:
            return 200 <= response.status_code < 300


def test_destination(settings, kind):
    """Send one requested test message, even if automatic alerts are disabled."""
    url = _text(settings.get(dict(_TARGETS)[kind]))
    if not url:
        return False, 'Save a destination for this service before testing.'
    token = _text(settings.get('NOTIFY_NTFY_TOKEN')) if kind == 'ntfy' else ''
    payload = {
        'schema_version': 1,
        'event': 'notification_test',
        'message': 'Media Collection Auditor notification test.',
        'observed_at': datetime.now(timezone.utc).isoformat(),
        'preview': _text(settings.get('DRY_RUN', 'true')).strip().lower() != 'false',
        'media_actions_authorized': False,
    }
    try:
        if _deliver(kind, url, token, payload):
            return True, 'Destination accepted the test. Check your channel or receiver.'
    except Exception:
        pass
    return False, 'Delivery could not be confirmed. Check the saved destination and receiver.'


class OperationalNotifications:
    """Try each event and destination once per incident in this process.

    Mark it before sending, even if delivery fails or the response is lost.
    Clear the event after the matching recovery succeeds. Restarting the app
    resets these in-memory delivery records.
    """
    def __init__(self,*,deliver=_deliver):
        self._deliver=deliver
        self._lock=Lock()
        self._attempted={}

    def clear(self,event):
        if event not in _MESSAGES:return
        with self._lock:
            self._attempted={key:None for key in self._attempted if key[0]!=event}

    def summary(self,settings,*,moved,deleted,freed_bytes=None):
        """Opt-in counts after a live scan that changed something. No titles, no deduplication."""
        try:
            if (not _enabled(settings.get('NOTIFY_SCAN_SUMMARY'))
                    or _text(settings.get('DRY_RUN','true')).strip().lower()!='false'
                    or not (moved or deleted)):
                return 0
            size=(f' About {freed_bytes/1e9:.1f} GB of title folders deleted.'
                  if type(freed_bytes) is int and freed_bytes>0 else '')
            payload={'schema_version':1,'event':'scan_summary',
                     'message':f'Auditor scan completed: {moved:d} moved, {deleted:d} deleted.{size} See Scans for details.',
                     'observed_at':datetime.now(timezone.utc).isoformat(),
                     'preview':False,'media_actions_authorized':False}
        except Exception:
            return 0
        delivered=0
        for kind,key in _TARGETS:
            url=_text(settings.get(key,''))
            if not url:continue
            token=_text(settings.get('NOTIFY_NTFY_TOKEN','')) if kind=='ntfy' else ''
            try:
                delivered+=bool(self._deliver(kind,url,token,dict(payload)))
            except Exception:
                pass
        return delivered

    def emit(self,settings,event):
        try:
            return self._emit(settings,event)
        except Exception:
            # A failed notification must not change the scan/settings result or expose raw errors.
            return {'status':'delivery_failed','attempted':0,'delivered':0}

    def _emit(self,settings,event):
        if event not in _MESSAGES:raise ValueError('Known operational event required')
        if not _enabled(settings.get('NOTIFY_OPERATIONAL_FAILURES')):
            return {'status':'disabled','attempted':0,'delivered':0}
        preview=_text(settings.get('DRY_RUN','true')).strip().lower()!='false'
        if preview and not _enabled(settings.get('NOTIFY_ON_DRY_RUN')):
            return {'status':'dry_run_suppressed','attempted':0,'delivered':0}
        payload={'schema_version':1,'event':event,'message':_MESSAGES[event],
                 'observed_at':datetime.now(timezone.utc).isoformat(),
                 'preview':preview,'media_actions_authorized':False}
        attempted=delivered=configured=0
        for kind,key in _TARGETS:
            url=_text(settings.get(key,''))
            if not url:continue
            configured+=1
            token=_text(settings.get('NOTIFY_NTFY_TOKEN','')) if kind=='ntfy' else ''
            identity=(event,hashlib.sha256((kind+'\0'+url+'\0'+token).encode()).digest())
            with self._lock:
                if identity in self._attempted:continue
                if len(self._attempted)>=32:self._attempted.pop(next(iter(self._attempted)))
                self._attempted[identity]=None
            attempted+=1
            try:
                delivered+=bool(self._deliver(kind,url,token,dict(payload)))
            except Exception:
                pass
        status=('no_destinations' if not configured else 'suppressed' if not attempted
                else 'delivered' if delivered==attempted else 'delivery_failed')
        return {'status':status,'attempted':attempted,'delivered':delivered}


NOTIFICATIONS=OperationalNotifications()
