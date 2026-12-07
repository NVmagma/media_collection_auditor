"""Prometheus text for saved tracking and the latest recorded scan. No titles or paths."""
from datetime import datetime

from app.bottleneck_report import STAGE_SECTIONS
from app.media_libraries import split_media_key
from app.title_lookup import PRECEDENCE


def _label(value):
    return str(value).replace('\\', '\\\\').replace('"', '\\"').replace('\n', ' ')


def render(*, state, history, run, libraries, revision):
    lines = []

    def metric(name, help_text, samples):
        lines.extend((f'# HELP {name} {help_text}', f'# TYPE {name} gauge'))
        for labels, value in samples:
            text = ','.join(f'{key}="{_label(item)}"' for key, item in labels)
            lines.append(f'{name}{"{" + text + "}" if text else ""} {value}')

    current = {}
    for stage, section in STAGE_SECTIONS:
        for key in state.get(section, {}):
            try:
                library, title = split_media_key(key)
            except (ValueError, TypeError):
                continue
            current.setdefault((library, title), set()).add(stage)
    counts = {(library, stage): 0 for library in libraries for stage in PRECEDENCE}
    for (library, _), stages in current.items():
        stage = next(candidate for candidate in PRECEDENCE if candidate in stages)
        if (library, stage) in counts:
            counts[library, stage] += 1
    metric('auditor_build_info', 'Running build.', [((('revision', revision or 'unknown'),), 1)])
    metric('auditor_titles', 'Tracked titles by library and current stage.',
           [((('library', library), ('stage', stage)), count) for (library, stage), count in counts.items()])
    run = run or {}
    for name, key, help_text in (
            ('auditor_scan_running', 'running', 'A scan is running.'),
            ('auditor_execution_blocked', 'execution_blocked', 'Scans are blocked pending review.')):
        metric(name, help_text, [((), int(run.get(key) is True))])
    latest = next((row for row in history if isinstance(row, dict) and row.get('finished_at')), None)
    if latest:
        try:
            finished = datetime.fromisoformat(latest['finished_at']).timestamp()
            metric('auditor_last_scan_timestamp_seconds', 'When the latest scan finished.', [((), int(finished))])
        except (ValueError, TypeError):
            pass
        metric('auditor_last_scan_success', 'The latest scan completed.', [((), int(latest.get('result') == 'completed'))])
        metric('auditor_last_scan_dry_run', 'The latest scan was a preview.', [((), int(latest.get('dry_run') is True))])
        for name, key in (('auditor_last_scan_moves', 'moves_completed'),
                          ('auditor_last_scan_deletions', 'deletions_completed')):
            if type(latest.get(key)) is int:
                metric(name, f'{key} in the latest scan.', [((), latest[key])])
    sizes = [row['freed_bytes'] for row in history if isinstance(row, dict) and type(row.get('freed_bytes')) is int]
    metric('auditor_recorded_freed_bytes', 'Size of titles deleted by the scans still in history.', [((), sum(sizes))])
    if latest and type(latest.get('freed_bytes')) is int:
        metric('auditor_last_scan_freed_bytes', 'Size of titles deleted by the latest scan.', [((), latest['freed_bytes'])])
    return '\n'.join(lines) + '\n'
