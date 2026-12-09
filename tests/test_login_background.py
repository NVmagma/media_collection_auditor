"""The sign-in screen has artwork without any setup, and a saved image replaces it."""
import web


def test_bundled_artwork_is_used_until_an_image_is_saved(tmp_path, monkeypatch):
    monkeypatch.setenv('WEB_LOGIN_IMAGE_FILE', str(tmp_path / 'login-background.jpg'))
    client = web.app.test_client()
    assert client.get('/login-background').mimetype == 'image/webp'
    (tmp_path / 'login-background.jpg').write_bytes(b'synthetic')
    assert client.get('/login-background').mimetype == 'image/jpeg'
