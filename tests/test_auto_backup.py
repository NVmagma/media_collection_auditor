from unittest.mock import Mock

from app.auto_backup import run_if_due


def run(settings, *, age=None, fail=False):
    api, alerts = Mock(), Mock()
    api.create.return_value = {'id': 'a' * 32}
    if fail:
        api.test_restore.side_effect = RuntimeError('private')
    result = run_if_due(settings, state_file='s', config_file='c', notifications=alerts,
                        workspace_api=api, age=lambda _: age)
    return result, api, alerts


def test_off_by_default_and_weekly():
    assert run({})[0] == 'disabled'
    on = {'AUTO_BACKUP_ENABLED': 'true'}
    result, api, _ = run(on, age=86400)
    assert result == 'not_due' and not api.create.called
    result, api, alerts = run(on, age=8 * 86400)
    assert result == 'created' and api.test_restore.called
    alerts.clear.assert_called_once_with('backup_failed')


def test_failed_restore_check_alerts():
    result, _, alerts = run({'AUTO_BACKUP_ENABLED': 'true'}, fail=True)
    assert result == 'failed'
    assert alerts.emit.call_args.args[1] == 'backup_failed'


def test_real_backup_is_created_restore_checked_and_then_not_due(tmp_path):
    from app.json_initialize import initialize
    logs = tmp_path / 'logs'
    logs.mkdir()
    initialize(logs)
    state, config = logs / 'auditor_state.json', logs / 'auditor_config.json'
    config.write_text('{"DRY_RUN":"true"}')
    config.chmod(0o600)
    arguments = dict(state_file=state, config_file=config, notifications=Mock())
    on = {'AUTO_BACKUP_ENABLED': 'true'}
    assert run_if_due(on, **arguments) == 'created'
    assert run_if_due(on, **arguments) == 'not_due'
    assert list((logs / '.auditor-backups' / '.restore-tests').glob('*/restore-test-complete.json'))


def test_scheduled_and_manual_live_scans_check_but_manual_preview_does_not(monkeypatch):
    from app import json_worker_service as service
    calls = Mock()
    monkeypatch.setattr(service, '_automatic_backup', calls)
    service._backup_after({'trigger': 'manual', 'dry_run': True})
    service._backup_after({'trigger': 'manual'})  # Failed before the mode was known.
    assert not calls.called
    service._backup_after({'trigger': 'manual', 'dry_run': False})
    service._backup_after({'trigger': 'scheduled', 'dry_run': True})
    assert calls.call_count == 2


def test_failure_log_names_the_cause_without_paths(capsys):
    from app.auto_backup import _reason
    assert _reason(RuntimeError('Private owned backup files required')) == 'RuntimeError: Private owned backup files required'
    assert _reason(PermissionError(13, 'Permission denied', '/private/path')) == 'PermissionError: Permission denied'
    assert _reason(RuntimeError('bad file /private/path')) == 'RuntimeError'
    assert _reason(ValueError('secret')) == 'ValueError'
