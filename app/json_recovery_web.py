"""Let administrators review pending operations. Never recover or repeat moves automatically."""
from copy import deepcopy
from time import monotonic
from urllib.parse import urlsplit
from flask import Blueprint,request,render_template

from app.json_operation_recovery import (review_pending_move,reconcile_pending_move,
    review_pending_sync,acknowledge_pending_sync,finish_pending_sync)
from app.json_scan_control import KEY
from app.json_tracking_store import JsonTrackingStore
from app.json_worker_service import enabled,settings_snapshot
from app.arr_title_transport import ArrTitleUpdate
from app.arr_delete_transport import ArrTitleDelete
from app.json_delete_execution import review_pending_delete,acknowledge_pending_delete


# Only these fixed messages are shown; other errors may contain service details.
SAFE_REASONS={
    'Arr file removal has not finished':'Arr no longer has the title, but its folder still holds files other than metadata.',
    'Deletion outcome not verified; no retry':'Arr still has the title (or could not confirm), and the delete is never sent again.',
    'Deletion outcome changed':'The two Arr readbacks disagreed. Review again.',
    'Deletion journal changed':'The saved deletion record no longer matches tracking.',
    'Deletion stage identity changed':'A lifecycle directory was replaced since the delete started.',
    'Deletion Arr endpoint changed':'The Arr address in Settings changed since the delete started.',
    'Removal contents changed':'The folder contents changed since the delete started.',
    'Removal title replaced':'The title folder was replaced since the delete started.',
    'Title location not unique':'The title folder also exists in another lifecycle directory.',
    'Tracking changed during review':'Tracking changed while reviewing. Review again.',
}

NEXT_STEPS={
    'Arr file removal has not finished':'Check the title folder in Removal for video or unknown files, move them out, then review again.',
    'Deletion outcome not verified; no retry':'Check the title in Radarr/Sonarr and that it is reachable, then review again.',
    'Deletion outcome changed':'Wait for Radarr/Sonarr to settle, then review again.',
    'Deletion stage identity changed':'Confirm the media share is mounted as before, then review again.',
    'Deletion Arr endpoint changed':'Restore the previous Arr address in Settings, then review again.',
    'Title location not unique':'Keep only one copy of the title folder, then review again.',
    'Tracking changed during review':'Review again.',
}


def create_blueprint(is_admin,load_settings=settings_snapshot):
    routes=Blueprint('json_recovery',__name__)
    def authorized():
        if not enabled(): return ('Not found',404)
        if not is_admin(): return ('Administrator sign-in required',401)
        if request.method=='POST':
            origin=request.headers.get('Origin') or request.headers.get('Referer')
            if not origin or urlsplit(origin).netloc != request.host: return ('Invalid origin',403)
        return None

    def adapters(values):
        def client(req):
            prefix='SONARR' if req.service=='sonarr' else 'RADARR'
            return ArrTitleUpdate(service=req.service,base_url=values.get(prefix+'_URL',''),
                token=values.get(prefix+'_API_KEY',''),source_path=req.arr_source_path,title_folder=req.title)
        def read(req):
            transport=client(req)
            return transport._request('GET',transport._url+'/'+str(req.title_id),monotonic()+30)
        def send(req):
            return client(req)(dict(service=req.service,title_id=req.title_id,
                root=req.arr_destination_root,monitored=req.monitored))
        return read,send

    @routes.route('/operation-recovery',methods=['GET','POST'])
    def recovery():
        refused=authorized()
        if refused: return refused
        review=None; result=None; error=None; pending=None
        try:
            values=deepcopy(load_settings())
            store=JsonTrackingStore(values.get('STATE_FILE','/app/logs/auditor_state.json'))
            with store.session() as session:
                journal=session.state.get(KEY,{}).get('journal')
                if journal:
                    pending={key:journal[key] for key in ('kind','library','title')}
            if request.method=='POST':
                if not pending: raise RuntimeError('No selected operation')
                read,send=adapters(values)
                action=request.form.get('action')
                if pending['kind']=='tv_season_delete':
                    from app.tv_season_recovery import recover_season_deletion
                    if action == 'review':
                        review = recover_season_deletion(store, settings=values)
                    elif action in ('cancel_unperformed_season_delete', 'restore_isolated_season', 'record_season_deletion'):
                        result = recover_season_deletion(store, settings=values, expected=request.form.get('fingerprint', ''))
                        if result['required_action'] != action: raise ValueError('Reviewed action changed')
                    else:
                        raise ValueError('Season deletion recovery never deletes media')
                    return render_template('json_recovery.html',pending=pending,review=review,result=result,error=None),200,{'Cache-Control':'no-store'}
                if pending['kind']=='tv_season_move':
                    from app.tv_season_recovery import recover_season
                    if action == 'review':
                        review = recover_season(store, settings=values)
                    elif action in ('acknowledge_season_move', 'cancel_unperformed_season_move'):
                        result = recover_season(store, settings=values, expected=request.form.get('fingerprint', ''))
                    else:
                        raise ValueError('Season recovery never repeats the folder move')
                    return render_template('json_recovery.html',pending=pending,review=review,result=result,error=None),200,{'Cache-Control':'no-store'}
                if pending['kind']=='orphan_quarantine':
                    from app.json_orphan_quarantine import review_pending_quarantine,reconcile_pending_quarantine
                    if action=='review':review=review_pending_quarantine(store,settings=values)
                    elif action in ('record_quarantine','cancel_unperformed_quarantine','restore_quarantine_source'):
                        result=reconcile_pending_quarantine(store,settings=values,expected_fingerprint=request.form.get('fingerprint'),restore_source=action=='restore_quarantine_source')
                    else:raise ValueError('Quarantine recovery never repeats the folder move')
                    return render_template('json_recovery.html',pending=pending,review=review,result=result,error=None),200,{'Cache-Control':'no-store'}
                if pending['kind']=='arr_delete':
                    def absent(req):
                        prefix='SONARR' if req.service=='sonarr' else 'RADARR'
                        if values.get(prefix+'_URL','')!=req.arr_base_url: raise RuntimeError('Deletion Arr endpoint changed')
                        transport=ArrTitleDelete(service=req.service,base_url=values.get(prefix+'_URL',''),
                            token=values.get(prefix+'_API_KEY',''),source_path=req.arr_source_path,title_folder=req.title)
                        return transport.read_absence(req.title_id)
                    def present(req):
                        prefix='SONARR' if req.service=='sonarr' else 'RADARR'
                        if values.get(prefix+'_URL','')!=req.arr_base_url: raise RuntimeError('Deletion Arr endpoint changed')
                        return ArrTitleDelete(service=req.service,base_url=values.get(prefix+'_URL',''),
                            token=values.get(prefix+'_API_KEY',''),source_path=req.arr_source_path,title_folder=req.title).read(req.title_id)
                    if action=='review': review=review_pending_delete(store,read_absence=absent,read_record=present)
                    elif action in ('acknowledge_delete','cancel_unperformed_delete'):
                        result=acknowledge_pending_delete(store,read_absence=absent,read_record=present,expected_fingerprint=request.form.get('fingerprint'),
                            expected_outcome='absent' if action=='acknowledge_delete' else 'unchanged')
                    else: raise ValueError('Deletion recovery cannot dispatch a delete')
                    return render_template('json_recovery.html',pending=pending,review=review,result=result,error=None),200,{'Cache-Control':'no-store'}
                if action=='review':
                    review=(review_pending_move if pending['kind']=='move' else review_pending_sync)(store,read_record=read)
                else:
                    actions={'record_move':reconcile_pending_move,'cancel_unperformed_move':reconcile_pending_move,
                             'acknowledge':acknowledge_pending_sync,'finish_arr_sync':finish_pending_sync}
                    if action not in actions: raise ValueError('Unknown action')
                    kwargs=dict(read_record=read,expected_fingerprint=request.form.get('fingerprint'))
                    if action=='finish_arr_sync': kwargs['send_update']=send
                    result=actions[action](store,**kwargs)
        except Exception as exc:
            error='The operation could not be verified. The retained journal was not automatically cleared or replayed. Review again before another action.'
            reason=SAFE_REASONS.get(str(exc)) if isinstance(exc,(RuntimeError,ValueError)) else None
            if reason:
                error+=' Reason: '+reason
                step=NEXT_STEPS.get(str(exc))
                if step: error+=' Next step: '+step
        return render_template('json_recovery.html',pending=pending,review=review,result=result,error=error), (409 if error else 200), {'Cache-Control':'no-store'}
    return routes
