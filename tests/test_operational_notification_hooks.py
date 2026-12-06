"""Send optional JSON failure alerts without private details or duplicate messages."""
from unittest.mock import Mock
from app import operational_notifications as alerts
from test_json_worker_service import service,cycle_case
from test_json_move_execution import move_case


def test_json_failures_deduplicate_and_success_rearms(cycle_case,monkeypatch):
    sent=[]
    notifier=alerts.OperationalNotifications(deliver=lambda *args:sent.append(args) or True)
    monkeypatch.setattr(alerts,'NOTIFICATIONS',notifier)
    cycle_case[1].update(NOTIFY_OPERATIONAL_FAILURES='true',NOTIFY_WEBHOOK_URL='https://example.invalid/hook')
    worker=service(cycle_case)
    worker.execute=lambda *args,**kwargs:{'result':'failed','pending_operation_present':False}
    for _ in range(2):
        assert worker.request()['status']=='queued'
        worker.run_once(trigger='manual')
    assert len(sent)==1 and 'private' not in str(sent)
    worker.execute=lambda *args,**kwargs:{'result':'completed','completed_moves':[]}
    worker.request();worker.run_once(trigger='manual')
    worker.execute=lambda *args,**kwargs:{'result':'failed'}
    worker.request();worker.run_once(trigger='manual')
    assert len(sent)==2


def _notifier(monkeypatch,sent):
    monkeypatch.setattr(alerts,'NOTIFICATIONS',alerts.OperationalNotifications(deliver=lambda *args:sent.append(args) or True))


def test_pending_operation_has_its_own_alert(cycle_case,monkeypatch):
    sent=[];_notifier(monkeypatch,sent)
    cycle_case[1].update(NOTIFY_OPERATIONAL_FAILURES='true',NOTIFY_WEBHOOK_URL='https://example.invalid/hook')
    worker=service(cycle_case)
    worker.execute=lambda *args,**kwargs:{'result':'failed','pending_operation_present':True}
    worker.request();worker.run_once(trigger='manual')
    assert [args[3]['event'] for args in sent]==['operation_review_required']


def test_scan_summary_is_opt_in_live_only_and_counts_only():
    sent=[]
    notifier=alerts.OperationalNotifications(deliver=lambda *args:sent.append(args) or True)
    values={'NOTIFY_WEBHOOK_URL':'https://example.invalid/hook','DRY_RUN':'false'}
    assert notifier.summary(values,moved=1,deleted=1)==0
    values['NOTIFY_SCAN_SUMMARY']='true'
    assert notifier.summary(values,moved=0,deleted=0)==0
    assert notifier.summary(dict(values,DRY_RUN='true'),moved=1,deleted=0)==0
    assert notifier.summary(values,moved=2,deleted=1)==1 and notifier.summary(values,moved=2,deleted=1)==1
    assert '2 moved, 1 deleted' in sent[0][3]['message']


def test_leftover_operation_alerts_at_startup(monkeypatch):
    from app import json_worker_service as workers
    sent=[];_notifier(monkeypatch,sent)
    values={'DRY_RUN':'false','NOTIFY_OPERATIONAL_FAILURES':'true','NOTIFY_WEBHOOK_URL':'https://example.invalid/hook'}
    monkeypatch.setattr(workers.SERVICE,'load_settings',lambda:values)
    monkeypatch.setattr(workers.SERVICE,'gate',lambda _:{'status':'review_required'})
    workers._alert_if_blocked()
    assert [args[3]['event'] for args in sent]==['operation_review_required']
