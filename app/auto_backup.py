"""Opt-in weekly private backup with a restore-copy check. Never restores or deletes anything."""
import os
import re
import time

from app import backup_workspace as workspace

INTERVAL_SECONDS = 7 * 86400 - 3600  # A scheduled run a few minutes early still counts as a week.


def newest_verified_age(config_file, *, now=None):
    """Seconds since the newest backup that still verifies, or None when there is none."""
    try:
        with workspace.root(config_file) as (path, fd, verify):
            stamps = sorted(((os.stat(name, dir_fd=fd, follow_symlinks=False).st_mtime, name)
                             for name in workspace._ids(fd)), reverse=True)
            for stamp, name in stamps[:5]:
                try:
                    workspace._packet(path, fd, name)
                except Exception:
                    continue
                return (time.time() if now is None else now) - stamp
    except FileNotFoundError:
        pass
    return None


def _reason(error):
    """A short cause for the log, without file paths or file contents."""
    detail = error.strerror if isinstance(error, OSError) else str(error) if isinstance(error, RuntimeError) else None
    if detail and re.fullmatch(r"[A-Za-z0-9 ;,'-]{1,120}", detail):
        return f'{type(error).__name__}: {detail}'
    return type(error).__name__


def run_if_due(settings, *, state_file, config_file, notifications, workspace_api=workspace, age=newest_verified_age):
    """Return 'disabled', 'not_due', 'created' or 'failed'. A failure alerts and changes no active file."""
    if str(settings.get('AUTO_BACKUP_ENABLED', 'false')).strip().lower() != 'true':
        print('[BACKUP] Skipped: weekly automatic backup is off.', flush=True)
        return 'disabled'
    try:
        seconds = age(config_file)
        if seconds is not None and seconds < INTERVAL_SECONDS:
            print('[BACKUP] Skipped: a verified backup is less than a week old.', flush=True)
            return 'not_due'
        created = workspace_api.create(state_file=state_file, config_file=config_file)
        workspace_api.test_restore(config_file=config_file, identifier=created['id'])
    except Exception as error:
        print(f'[BACKUP] Automatic backup or restore check failed ({_reason(error)}); open Backups to review.', flush=True)
        notifications.emit(settings, 'backup_failed')
        return 'failed'
    notifications.clear('backup_failed')
    print('[BACKUP] Automatic backup created and restore copy verified.', flush=True)
    return 'created'
