import os
import time

from app.cleanup_review import BLOCKERS, NEXT_STEPS
from app.future_files import future_files


def test_only_future_files_are_named_and_nothing_changes(tmp_path):
    (tmp_path / 'Season 1').mkdir()
    old, new = tmp_path / 'Season 1' / 'old.mkv', tmp_path / 'Season 1' / 'new.mkv'
    for path in (old, new):
        path.write_bytes(b'x')
    later = time.time() + 10 ** 8
    os.utime(new, (later, later))
    files, total, complete = future_files(str(tmp_path), now=time.time() + 60, deadline=float('inf'))
    assert complete and total == 1 and files[0][0] == os.path.join('Season 1', 'new.mkv')
    assert new.stat().st_mtime == later


def test_unreadable_or_slow_folder_is_incomplete(tmp_path):
    (tmp_path / 'a').write_bytes(b'x')
    assert future_files(str(tmp_path / 'missing'), now=0, deadline=float('inf'))[2] is False
    assert future_files(str(tmp_path), now=0, deadline=-1)[2] is False


def test_every_cleanup_reason_has_a_next_step():
    assert set(NEXT_STEPS) == BLOCKERS


def test_skipped_titles_get_a_next_step_but_completed_ones_do_not():
    from app.scan_details import REASONS, NEXT_STEPS, project_details
    assert set(NEXT_STEPS) <= set(REASONS)
    def item(outcome):
        return {'library': 'Movies', 'title': 'A', 'stage': 'Waiting', 'destination': None,
                'reason_code': 'arr_record_missing', 'outcome': outcome}
    rows = project_details({'schema_version': 1, 'total_records': 2, 'items': [item('skipped'), item('completed')]})['items']
    assert 'Radarr/Sonarr' in rows[0]['next_step'] and rows[1]['next_step'] == ''
