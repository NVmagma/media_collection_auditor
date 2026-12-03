"""Move a folder on Linux without overwriting an existing destination.

Do not fall back to os.rename by default. Another process could create the
destination after the initial check. If the filesystem cannot do this safely,
stop and leave the pending intent in place.

NFS cannot do a no-replace rename. Setting ALLOW_NFS_DIRECTORY_RENAME=true allows
a narrow fallback for directories only: the destination must be absent just
before a plain rename. A directory rename cannot replace a directory that has
content (it fails with ENOTEMPTY) or a file (ENOTDIR). The one gap is an empty
folder that appears in the instant between the check and the rename.
"""

from __future__ import annotations

import ctypes
import errno
import os
from pathlib import Path
import sys
import stat

_AT_FDCWD = -100
_RENAME_NOREPLACE = 1
FALLBACK_SETTING = "ALLOW_NFS_DIRECTORY_RENAME"


def rename_directory_noreplace(source: str | Path, destination: str | Path) -> None:
    """Rename in one step without overwriting a destination that appeared after our check."""
    if sys.platform != "linux":
        raise RuntimeError("Atomic no-replace rename requires Linux")
    source, destination = os.fspath(source), os.fspath(destination)
    _renameat2(_AT_FDCWD, source, _AT_FDCWD, destination)


def _fallback_enabled():
    """Saved dashboard settings win over the container variable, as for other settings."""
    from app.config_store import setting
    return str(setting(FALLBACK_SETTING, "false")).strip().lower() == "true"


def _guarded_directory_rename(source_fd, source, destination_fd, destination):
    """Rename a directory only if the destination is absent just before the call."""
    source_dir = None if source_fd == _AT_FDCWD else source_fd
    destination_dir = None if destination_fd == _AT_FDCWD else destination_fd
    if not stat.S_ISDIR(os.stat(source, dir_fd=source_dir, follow_symlinks=False).st_mode):
        raise RuntimeError("Atomic no-replace rename unsupported for non-directories")
    try:
        os.stat(destination, dir_fd=destination_dir, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), destination)
    os.rename(source, destination, src_dir_fd=source_dir, dst_dir_fd=destination_dir)


def _renameat2(source_fd, source, destination_fd, destination):
    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        raise RuntimeError("renameat2 unavailable; refusing unsafe fallback")
    renameat2.argtypes = [
        ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
        ctypes.c_char_p, ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int
    rc = renameat2(source_fd, os.fsencode(source),
                   destination_fd, os.fsencode(destination), _RENAME_NOREPLACE)
    if rc != 0:
        error = ctypes.get_errno()
        if error in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP, errno.ENOTSUP):
            if _fallback_enabled():
                return _guarded_directory_rename(source_fd, source, destination_fd, destination)
            raise RuntimeError("Atomic no-replace rename unsupported") from OSError(
                error, os.strerror(error))
        raise OSError(error, os.strerror(error), destination)


def rename_directory_noreplace_at(source_parent_fd, source_name,
                                  destination_parent_fd, destination_name):
    """Rename one entry using open parent directories, without overwriting anything.

    Changing a parent path cannot redirect this call. Another program can still
    replace the source entry; the rename does not require a particular inode.
    """
    if sys.platform != "linux":
        raise RuntimeError("Atomic no-replace rename requires Linux")
    for name in (source_name, destination_name):
        if (not isinstance(name, str) or not name or name in (".", "..")
                or "/" in name or chr(92) in name or chr(0) in name):
            raise ValueError("Single safe rename entry name required")
    for fd in (source_parent_fd, destination_parent_fd):
        if type(fd) is not int or fd < 0 or not stat.S_ISDIR(os.fstat(fd).st_mode):
            raise ValueError("Held directory descriptor required")
    _renameat2(source_parent_fd, source_name, destination_parent_fd, destination_name)
