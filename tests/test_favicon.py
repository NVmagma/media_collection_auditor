from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'app'


def test_every_page_links_the_tab_icon():
    pages = [p for p in (ROOT / 'templates').glob('*.html') if '</title>' in p.read_text()]
    assert pages and all('/static/favicon.png' in p.read_text() for p in pages)
    for name in ('favicon.png', 'apple-touch-icon.png'):
        assert (ROOT / 'static' / name).read_bytes().startswith(b'\x89PNG')


def test_tab_icon_is_served_before_sign_in():
    from app.web import app
    assert app.test_client().get('/static/favicon.png').mimetype == 'image/png'
