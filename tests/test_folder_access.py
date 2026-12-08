"""Folders the auditor cannot write to are reported before a move fails."""
from app import folder_access


def test_unwritable_stage_and_season_folders_are_reported(tmp_path, monkeypatch):
    for name in ('TV', 'TV_hold', 'TV_seasons_leaving_soon/Show'):
        (tmp_path / name).mkdir(parents=True)
    settings = {'MEDIA_PATH': str(tmp_path), 'ENABLE_MOVIES': 'false', 'ENABLE_TV': 'true',
                'ENABLE_TV_SEASON_RETENTION': 'true'}
    monkeypatch.setattr(folder_access.os, 'access', lambda *a, **k: True)
    assert folder_access.unwritable_folders(settings) == []
    monkeypatch.setattr(folder_access.os, 'access', lambda path, mode: not str(path).endswith('Show'))
    found = folder_access.unwritable_folders(settings)
    assert [row['title'] for row in found] == [str(tmp_path / 'TV_seasons_leaving_soon' / 'Show')]
    assert 'not recursively' in found[0]['hint']
    monkeypatch.setattr(folder_access.os, 'access', lambda path, mode: False)
    assert str(tmp_path / 'TV_hold') in [row['title'] for row in folder_access.unwritable_folders(settings)]
