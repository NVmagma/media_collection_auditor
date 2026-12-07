import pytest

from app.orphan_inventory import chapter_file, inspect_title


@pytest.mark.parametrize('base,name,expected', [
    ('./Season 1/.chapters', 'Ep 1_chapters.xml', True),
    ('./.chapters', 'EP_CHAPTERS.XML', True),
    ('./Season 1', 'Ep_chapters.xml', False),
    ('./.chapters', 'settings.xml', False),
    ('./.chapters/more', 'Ep_chapters.xml', False),
])
def test_only_jellyfin_chapter_exports(base, name, expected):
    assert chapter_file(base, name) is expected


def title(tmp_path, *names):
    folder = tmp_path / 'Show'
    for name in names:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'<Chapters/>')
    return str(folder)


def test_chapters_only_folder_is_metadata_but_other_xml_blocks(tmp_path):
    assert inspect_title(title(tmp_path, 'Season 1/.chapters/a_chapters.xml'))['status'] == 'metadata_only'
    assert inspect_title(title(tmp_path, 'Season 1/other.xml'))['status'] == 'unknown_files'


def test_video_named_like_chapters_still_counts_as_video(tmp_path):
    folder = title(tmp_path, '.chapters/a_chapters.xml')
    with open(folder + '/.chapters/a_chapters.xml', 'wb') as handle:
        handle.write(b'\x1aE\xdf\xa3' + b'0' * 12)
    assert inspect_title(folder)['status'] == 'video_present'


def test_review_hint_uses_the_recorded_reason():
    from app.media_libraries import media_key_for
    from app.web import explain_untracked
    issues = [{'library': 'TV', 'title': 'Show', 'untracked': True, 'hint': 'general'},
              {'library': 'TV', 'title': 'Other', 'untracked': True, 'hint': 'general'}]
    history = [{'json_decisions': [{'media_key': media_key_for('TV', 'Show'), 'reason': 'no_video_unknown_files'}]}]
    explain_untracked(issues, history)
    assert issues[0]['hint'].startswith('Last scan: No recognized video') and issues[1]['hint'] == 'general'
