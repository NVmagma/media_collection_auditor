import json
import re
from pathlib import Path

from app.metrics import render

FOLDER = Path(__file__).resolve().parents[1] / 'docs' / 'monitoring'


def test_dashboard_and_rules_only_use_metrics_the_app_exports():
    text = render(state={}, libraries=['Movies'], run={}, revision=None, history=[{
        'finished_at': '2026-01-01T00:00:00+00:00', 'result': 'completed', 'moves_completed': 0,
        'deletions_completed': 0, 'freed_bytes': 0}])
    exported = set(re.findall(r'^# TYPE (\w+)', text, re.M))
    board = json.loads((FOLDER / 'grafana-dashboard.json').read_text())
    used = ' '.join(target['expr'] for panel in board['panels'] for target in panel['targets'])
    used += ' ' + (FOLDER / 'prometheus-rules.yaml').read_text()
    used = used.replace('(moves|deletions)', 'moves auditor_last_scan_deletions')
    assert set(re.findall(r'auditor_[a-z_]+', used)) - {'auditor_last_scan_'} <= exported
