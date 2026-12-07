"""Name the files whose future dates make a scan skip a show. Reads only; changes nothing."""
import os
import time
from datetime import datetime

from app.json_worker_cycle import stage_paths
from app.media_libraries import split_media_key

SHOWN = 5


def future_files(path, *, now, deadline, clock=time.monotonic):
    """(files dated after `now` as (relative name, date), total found, whether the folder was fully read)."""
    found, total, pending = [], 0, ['']
    try:
        while pending:
            folder = pending.pop()
            with os.scandir(os.path.join(path, folder)) as entries:
                for entry in sorted(entries, key=lambda item: item.name):
                    if clock() > deadline:
                        return found, total, False
                    name = os.path.join(folder, entry.name)
                    if entry.is_symlink():
                        continue
                    if entry.is_dir():
                        pending.append(name)
                    modified = entry.stat(follow_symlinks=False).st_mtime
                    if modified > now:
                        total += 1
                        if len(found) < SHOWN:
                            found.append((name, datetime.fromtimestamp(modified).strftime('%Y-%m-%d')))
    except (OSError, OverflowError, ValueError):
        return found, total, False
    return found, total, True


def future_dated_titles(history, settings, *, limit=10, seconds=3):
    """Titles the latest scan skipped for future dates, with the files responsible."""
    latest = history[0] if history and isinstance(history[0], dict) else {}
    deadline, rows = time.monotonic() + seconds, []
    for row in latest.get('json_decisions') or ():
        if len(rows) == limit:
            break
        if not isinstance(row, dict) or row.get('reason') != 'future_content_timestamp':
            continue
        try:
            library, title = split_media_key(row['media_key'])
            path = stage_paths(settings, library)[0][row['stage']] + '/' + title
        except (ValueError, KeyError, TypeError, RuntimeError, AttributeError):
            continue
        files, total, complete = future_files(path, now=time.time(), deadline=deadline)
        rows.append({'library': library, 'title': title, 'stage': row['stage'], 'folder': path,
                     'files': files, 'total': total, 'complete': complete})
    return rows
