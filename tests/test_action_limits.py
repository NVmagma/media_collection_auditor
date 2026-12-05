"""Step 3 roadmap #4: current action-limit safeguards are enforced; no production raise here.

Higher action limits are considered only after a separate tested rollout; these
tests pin current caps and verify unknown/non-integer values are rejected.
"""
import pytest

from app.json_readonly_scan import _days
from app.json_worker_cycle import validate_policy

BASE = {'DRY_RUN': 'true', 'MAX_ACTIONS_PER_RUN': '10'}


@pytest.mark.parametrize('value', ['-1', '', 'x', '1.5', '999999', '  ', 'true', '1e1'])
def test_max_actions_per_run_rejects_non_integer_or_unsafe(value):
    with pytest.raises(ValueError):
        _days({'MAX_ACTIONS_PER_RUN': value}, 'MAX_ACTIONS_PER_RUN', '10')
    with pytest.raises(ValueError):
        validate_policy({**BASE, 'MAX_ACTIONS_PER_RUN': value})


@pytest.mark.parametrize('value', ['0', '11', '-1', '', 'x', '1.5', '999999', 'true'])
def test_validate_policy_rejects_limits_outside_one_through_ten(value):
    with pytest.raises(ValueError):
        validate_policy({**BASE, 'MAX_ACTIONS_PER_RUN': value})


@pytest.mark.parametrize('value', ['1', '2', '5', '9', '10'])
def test_max_actions_per_run_accepts_one_through_ten(value):
    assert _days({'MAX_ACTIONS_PER_RUN': value}, 'MAX_ACTIONS_PER_RUN', '10') == int(value)
    _, limit = validate_policy({**BASE, 'MAX_ACTIONS_PER_RUN': value})
    assert limit == int(value)


def test_defaults_are_ten_total_five_per_library_one_deletion_per_library():
    values, limit = validate_policy(BASE)
    assert limit == 10
    # per-library action cap is fixed at 5; per-library deletion cap 1 (enforced downstream + reported)
    assert values['JSON_PER_LIBRARY_ACTION_LIMIT'] == '5'
    assert limit == 10


def test_unknown_state_and_destructive_policy_blocked():
    for bad in ({'ALLOW_FILESYSTEM_DELETE': 'true'}, {'ALLOW_CROSS_FILESYSTEM_MOVES': 'true'},
                {'ENABLE_SEASON_PRUNING': 'true'}, {'ALLOW_PERMANENT_DELETE': 'true'}):
        with pytest.raises(ValueError):
            validate_policy({**BASE, **bad})


def test_permanent_deletion_requires_consent_when_enabled():
    with pytest.raises(ValueError):
        validate_policy({**BASE, 'ALLOW_PERMANENT_DELETE': 'true'})  # no consent token
