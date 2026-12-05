"""Test Linux no-overwrite renames using temporary folders."""

import errno
import sys

import pytest

from app import atomic_rename
from app.atomic_rename import rename_directory_noreplace, rename_directory_noreplace_at

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only primitive")


def test_rename_to_absent_destination(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "destination"
    source.mkdir()
    (source / "payload").write_text("original")
    rename_directory_noreplace(source, destination)
    assert not source.exists()
    assert (destination / "payload").read_text() == "original"


def test_existing_empty_destination_is_not_replaced(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "destination"
    source.mkdir()
    destination.mkdir()
    (source / "payload").write_text("original")
    with pytest.raises(OSError) as caught:
        rename_directory_noreplace(source, destination)
    assert caught.value.errno in (errno.EEXIST, errno.ENOTEMPTY)
    assert (source / "payload").read_text() == "original"
    assert destination.is_dir()


def test_existing_file_destination_is_not_replaced(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "destination"
    source.mkdir()
    destination.write_text("other")
    with pytest.raises(OSError):
        rename_directory_noreplace(source, destination)
    assert source.is_dir()
    assert destination.read_text() == "other"




@pytest.fixture
def nfs_like(monkeypatch):
    """Make the kernel report no support for the no-replace flag, as NFS does."""
    class Libc:
        def __getattr__(self, name):
            def renameat2(*args):
                import ctypes
                ctypes.set_errno(errno.EINVAL)
                return -1
            return renameat2
    monkeypatch.setattr(atomic_rename.ctypes, "CDLL", lambda *a, **k: Libc())


def test_unsupported_filesystem_stops_by_default(nfs_like, tmp_path, monkeypatch):
    monkeypatch.delenv("ALLOW_NFS_DIRECTORY_RENAME", raising=False)
    source, destination = tmp_path / "source", tmp_path / "destination"
    source.mkdir()
    with pytest.raises(RuntimeError, match="unsupported"):
        rename_directory_noreplace(source, destination)
    assert source.is_dir() and not destination.exists()


def test_fallback_moves_directory_to_absent_destination(nfs_like, tmp_path, monkeypatch):
    monkeypatch.setenv("ALLOW_NFS_DIRECTORY_RENAME", "true")
    source, destination = tmp_path / "source", tmp_path / "destination"
    source.mkdir()
    (source / "payload").write_text("original")
    rename_directory_noreplace(source, destination)
    assert not source.exists() and (destination / "payload").read_text() == "original"


@pytest.mark.parametrize("kind", ["empty_dir", "full_dir", "file"])
def test_fallback_never_replaces_an_existing_destination(nfs_like, tmp_path, monkeypatch, kind):
    monkeypatch.setenv("ALLOW_NFS_DIRECTORY_RENAME", "true")
    source, destination = tmp_path / "source", tmp_path / "destination"
    source.mkdir()
    (source / "payload").write_text("original")
    if kind == "file":
        destination.write_text("other")
    else:
        destination.mkdir()
        if kind == "full_dir":
            (destination / "keep").write_text("other")
    with pytest.raises(FileExistsError):
        rename_directory_noreplace(source, destination)
    assert (source / "payload").read_text() == "original"


def test_fallback_refuses_files_and_symlinks(nfs_like, tmp_path, monkeypatch):
    monkeypatch.setenv("ALLOW_NFS_DIRECTORY_RENAME", "true")
    target = tmp_path / "target"
    target.mkdir()
    (tmp_path / "plain").write_text("x")
    (tmp_path / "link").symlink_to(target)
    for name in ("plain", "link"):
        with pytest.raises(RuntimeError, match="non-directories"):
            rename_directory_noreplace(tmp_path / name, tmp_path / (name + "_new"))
        assert not (tmp_path / (name + "_new")).exists()


def test_fallback_works_with_held_directory_descriptors(nfs_like, tmp_path, monkeypatch):
    import os
    monkeypatch.setenv("ALLOW_NFS_DIRECTORY_RENAME", "true")
    (tmp_path / "a" / "Title").mkdir(parents=True)
    (tmp_path / "b").mkdir()
    a, b = os.open(tmp_path / "a", os.O_RDONLY), os.open(tmp_path / "b", os.O_RDONLY)
    try:
        rename_directory_noreplace_at(a, "Title", b, "Title")
    finally:
        os.close(a), os.close(b)
    assert (tmp_path / "b" / "Title").is_dir() and not (tmp_path / "a" / "Title").exists()


def test_saved_dashboard_setting_enables_and_overrides_environment(nfs_like, tmp_path, monkeypatch):
    from app import config_store
    config = tmp_path / "config.json"
    monkeypatch.setattr(config_store, "CONFIG_FILE", config)
    monkeypatch.setenv("ALLOW_NFS_DIRECTORY_RENAME", "false")
    config.write_text('{"ALLOW_NFS_DIRECTORY_RENAME": "true"}')
    source, destination = tmp_path / "source", tmp_path / "destination"
    source.mkdir()
    rename_directory_noreplace(source, destination)
    assert destination.is_dir()
    config.write_text('{"ALLOW_NFS_DIRECTORY_RENAME": "false"}')
    monkeypatch.setenv("ALLOW_NFS_DIRECTORY_RENAME", "true")
    second = tmp_path / "second"
    second.mkdir()
    with pytest.raises(RuntimeError, match="unsupported"):
        rename_directory_noreplace(second, tmp_path / "second_new")


def test_setting_is_on_the_settings_page_and_off_by_default():
    from app import config_store
    assert "ALLOW_NFS_DIRECTORY_RENAME" in config_store.FIELDS["Safety"]
    assert config_store.DEFAULTS["ALLOW_NFS_DIRECTORY_RENAME"] == "false"
    assert "ALLOW_NFS_DIRECTORY_RENAME" in config_store.BOOLS
