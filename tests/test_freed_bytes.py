import os

from app.json_delete_execution import title_bytes
from app.upcoming import freed_total


def test_title_size_counts_files_only(tmp_path):
    (tmp_path / 'Title' / '.chapters').mkdir(parents=True)
    (tmp_path / 'Title' / 'a.mkv').write_bytes(b'12345')
    (tmp_path / 'Title' / '.chapters' / 'x.jpg').write_bytes(b'12')
    fd = os.open(tmp_path, os.O_RDONLY)
    try:
        assert title_bytes(fd, 'Title') == 7
        assert title_bytes(fd, 'Missing') is None
    finally:
        os.close(fd)


def test_total_ignores_unmeasured_scans():
    assert freed_total([{'freed_bytes': 10, 'deletions_completed': 1}, {'freed_bytes': None}, {}]) == (10, 1)
