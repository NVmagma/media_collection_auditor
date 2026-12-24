import errno
import os

import pytest

from app.data_folder import data_folder_problem


def test_missing_folder_or_file_is_a_new_install(tmp_path):
    assert data_folder_problem(tmp_path / "none" / "auditor_config.json") is None
    assert data_folder_problem(tmp_path / "auditor_config.json") is None


def test_readable_settings_are_fine(tmp_path):
    config = tmp_path / "auditor_config.json"
    config.write_text("{}")
    assert data_folder_problem(config) is None


@pytest.mark.parametrize("code,word", [(errno.ESTALE, "stale"), (errno.EACCES, "not allowed"), (errno.EIO, "read error")])
def test_unreadable_folder_is_explained(tmp_path, monkeypatch, code, word):
    def fail(path):
        raise OSError(code, os.strerror(code))
    monkeypatch.setattr(os, "scandir", fail)
    problem = data_folder_problem(tmp_path / "auditor_config.json")
    assert problem["folder"] == str(tmp_path)
    assert word in problem["hint"]


@pytest.mark.parametrize("path,json_reply", [("/", False), ("/login", False), ("/setup", False),
                                             ("/api/v1/readiness", True), ("/metrics", True)])
def test_web_reports_storage_instead_of_signing_in(monkeypatch, path, json_reply):
    import web
    monkeypatch.setattr(web, "data_folder_problem",
                        lambda _: {"folder": "/app/logs", "error": "Stale file handle", "hint": "Restart."})
    client = web.app.test_client()
    response = client.get(path)
    assert response.status_code == 503
    if json_reply:
        assert response.get_json()["status"] == "storage_unavailable"
    else:
        assert b"have not been reset" in response.data
    assert client.get("/health").status_code == 200
