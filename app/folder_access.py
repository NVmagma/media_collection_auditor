"""Warn about lifecycle folders the auditor cannot write to. Reads only; changes no permissions."""
import os

from app.json_worker_cycle import stage_paths
from app.media_libraries import configured_media_libraries
from app.tv_season_review import season_holding_root

LIMIT = 500  # Show folders checked inside season Holding.


def _blocked(path):
    """True only for an existing directory without write access. Missing folders are reported elsewhere."""
    return os.path.isdir(path) and not os.access(path, os.W_OK | os.X_OK)


def _finding(library, path):
    return {'library': library, 'title': path, 'forget_stage': None,
            'detail': 'The auditor cannot write to this folder, so moves into or out of it will fail.',
            'hint': f'Give user {os.getuid()}:{os.getgid()} write access to this directory only, '
                    'not recursively.'}


def unwritable_folders(settings):
    findings = []
    try:
        libraries = configured_media_libraries(settings, allow_none=True)
        for library in libraries:
            findings += [_finding(library.name, path)
                         for path in stage_paths(settings, library.name)[0].values() if _blocked(path)]
        if str(settings.get('ENABLE_TV_SEASON_RETENTION', 'false')).lower() == 'true':
            root = str(season_holding_root(settings))
            if _blocked(root):
                findings.append(_finding('TV seasons', root))
            if os.path.isdir(root):
                with os.scandir(root) as entries:
                    for index, entry in enumerate(entries):
                        if index >= LIMIT:
                            break
                        if (entry.is_dir(follow_symlinks=False) and not entry.name.startswith('.')
                                and _blocked(entry.path)):
                            findings.append(_finding('TV seasons', entry.path))
    except (OSError, ValueError, RuntimeError, KeyError):
        pass  # A broken path setup has its own findings; never break the dashboard.
    return findings
