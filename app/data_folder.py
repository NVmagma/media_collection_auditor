"""Say clearly when the data folder cannot be read, instead of looking like a new install."""
import errno
import os

HINTS = {
    errno.ESTALE: "The network mount has gone stale. Restarting the container remounts it.",
    errno.EACCES: "The container user is not allowed to read it. Check the user it runs as and the folder owner.",
    errno.EPERM: "The container user is not allowed to read it. Check the user it runs as and the folder owner.",
    errno.EIO: "The storage returned a read error. Check the disk or file server.",
    errno.ENOTCONN: "The connection to the storage was lost. Check the file server, then restart the container.",
}


def data_folder_problem(config_file):
    """Return what is wrong, or None. A folder or settings file that does not exist yet is not a problem."""
    try:
        with os.scandir(config_file.parent) as entries:
            next(entries, None)
        with open(config_file, "rb") as handle:
            handle.read(1)
    except FileNotFoundError:
        return None
    except OSError as error:
        return {"folder": str(config_file.parent),
                "error": os.strerror(error.errno) if error.errno else type(error).__name__,
                "hint": HINTS.get(error.errno, "Check the volume mounted at this folder.")}
    return None
