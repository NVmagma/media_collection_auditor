"""What the next scheduled scan could do, from saved dates. An estimate that authorizes nothing."""
import os
import time
from datetime import timedelta

from app.bottleneck_report import STAGE_SECTIONS, TIME_REASONS, _age_days, _thresholds, blockers
from app.media_libraries import configured_media_libraries, split_media_key
from app.title_lookup import PRECEDENCE

ACTIONS = {'Removal': 'delete', 'Holding': 'removal', 'Waiting': 'holding'}


def due_titles(*, state, history, settings, at, protected):
    """Titles whose stage timer will have run out at `at`, split by what could happen to them."""
    libraries = {lib.name: lib for lib in configured_media_libraries(settings, allow_none=True)}
    current = {}
    for stage, section in STAGE_SECTIONS:
        for key, since in state.get(section, {}).items():
            try:
                library, title = split_media_key(key)
            except (ValueError, TypeError):
                continue
            if library in libraries:
                current.setdefault((library, title), {})[stage] = since
    held = {(row['library'], row['title']): row for row in blockers(history, set(libraries))['rows']
            if row['reason_code'] not in TIME_REASONS | {'action_cap', 'no_transition'}
            and row['outcome'] == 'skipped'}
    groups = {name: [] for name in ('delete', 'removal', 'holding', 'held', 'protected')}
    for (library, title), stages in sorted(current.items()):
        stage = next(candidate for candidate in PRECEDENCE if candidate in stages)
        days = _thresholds(settings, libraries[library])[stage]
        age = _age_days(stages[stage], at)
        if days is None or age is None or age < days:
            continue
        row = {'library': library, 'title': title, 'stage': stage, 'age_days': age, 'note': ''}
        if (library, title) in protected:
            groups['protected'].append(row)
        elif (library, title) in held:
            row['note'] = held[library, title].get('reason') or held[library, title]['reason_code']
            groups['held'].append(row)
        else:
            groups[ACTIONS[stage]].append(row)
    for rows in groups.values():
        rows.sort(key=lambda row: (-row['age_days'], row['library'], row['title']))
    return groups


def freed_total(history):
    """(bytes, deletions) from recorded scans that measured what they deleted."""
    rows = [row for row in history if isinstance(row, dict) and type(row.get('freed_bytes')) is int
            and row['freed_bytes'] > 0]
    return (sum(row['freed_bytes'] for row in rows),
            sum(row.get('deletions_completed') or 0 for row in rows))


def folder_size(path, deadline, clock=time.monotonic):
    """Bytes in a title folder, or None when it cannot be measured completely in time."""
    total, pending = 0, [path]
    try:
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if clock() > deadline:
                        return None
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
    except OSError:
        return None
    return total


def scan_time(next_run, now, zone):
    """The next scheduled scan as local naive time; the current time if unknown or past."""
    from datetime import datetime
    try:
        at = datetime.fromisoformat(next_run).astimezone(zone).replace(tzinfo=None)
    except (TypeError, ValueError):
        return now
    return at if now <= at <= now + timedelta(days=8) else now
