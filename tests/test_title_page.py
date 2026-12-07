from app.media_libraries import media_key_for
from app.title_lookup import decision_history


def record(reason, **extra):
    return {'worker_mode': 'json_serialized', 'dry_run': False, 'started_at': 'then', **extra,
            'json_decisions': [{'media_key': media_key_for('Movies', 'One (2001)'), 'reason': reason,
                                'stage': 'Waiting', 'outcome': 'held'}]}


def test_history_is_per_title_newest_first_and_bounded():
    rows = decision_history([record('waiting_period'), record('made up')] + [record('waiting_period')] * 20,
                            'Movies', 'One (2001)')
    assert len(rows) == 10
    assert rows[0]['reason_code'] == 'waiting_period' and rows[1]['reason_code'] == 'policy_review'
    assert decision_history([record('waiting_period')], 'TV', 'One (2001)') == []


def test_page_requires_sign_in():
    from app.web import app
    response = app.test_client().get('/title?library=Movies&title=One')
    assert response.status_code == 302
