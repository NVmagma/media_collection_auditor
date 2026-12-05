"""Recognize housekeeping entries without treating them as media titles."""
import re
import stat

# An NFS client leaves ".nfs..." behind when a file is deleted while another process still has it open.
_NFS_SILLY_RENAME = re.compile(r'\.nfs[0-9A-Za-z._-]{4,}')


def is_housekeeping(name, mode):
    return ((name == '.DS_Store' and stat.S_ISREG(mode))
            or (name == '.deletedByTMM' and stat.S_ISDIR(mode))
            or (stat.S_ISREG(mode) and _NFS_SILLY_RENAME.fullmatch(name) is not None))
