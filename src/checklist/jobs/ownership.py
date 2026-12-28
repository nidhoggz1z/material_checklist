"""A process-owned lock survives stale lock files and releases on process exit."""
from contextlib import contextmanager
import errno
import os
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class StorageOwned(RuntimeError):
    """Another service process is using this storage."""


@contextmanager
def exclusive_owner(path: Path):
    with path.open("a+b", buffering=0) as lock:
        # Always lock the same byte, and leave the file in place after release.
        # Unlinking an active lock file can let different owners lock different inodes.
        lock.seek(0)
        try:
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            raise StorageOwned("Checklist storage already has an owner") from None
        yield
