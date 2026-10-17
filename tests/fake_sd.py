"""
A stand-in for sd_driver that keeps the "card" in a temporary directory.

Mirrors the two functions storage.py calls on the driver. Failures are
injected by setting an errno on the instance; the next matching call raises
OSError with it, like the real driver does when the card misbehaves.
"""

import errno
import os


class FakeSdDriver:
    """In-memory replacement for the sd_driver module."""

    def __init__(self, root: str):
        self.root = root
        self.mounted = False
        self.fail_mount: int | None = None
        self.unmount_result = True
        self.mount_calls = 0
        self.unmount_calls = 0

    def mount(self, mount_point: str):
        self.mount_calls += 1
        if self.mounted:
            # vfs.mount on a point that is already mounted
            raise OSError(errno.EPERM, os.strerror(errno.EPERM))
        if self.fail_mount is not None:
            raise OSError(self.fail_mount, os.strerror(self.fail_mount))
        os.makedirs(self.root, exist_ok=True)
        self.mounted = True
        return object()  # the card handle; storage only keeps a reference

    def unmount(self, mount_point: str) -> bool:
        self.unmount_calls += 1
        was_mounted = self.mounted
        self.mounted = False
        return was_mounted and self.unmount_result


class FailingFile:
    """
    Wraps a real file object and raises on write/flush once told to.

    Lets a test take the card away in the middle of a run without touching
    the fake driver: storage opens the log file itself, so the failure has to
    come from the file handle.
    """

    def __init__(
        self,
        inner,
        fail_write: int | None = None,
        fail_flush: int | None = None,
    ):
        self._inner = inner
        self.fail_write = fail_write
        self.fail_flush = fail_flush

    def write(self, data):
        if self.fail_write is not None:
            raise OSError(self.fail_write, os.strerror(self.fail_write))
        return self._inner.write(data)

    def flush(self):
        if self.fail_flush is not None:
            raise OSError(self.fail_flush, os.strerror(self.fail_flush))
        return self._inner.flush()

    def close(self):
        return self._inner.close()


EIO = errno.EIO
ENODEV = errno.ENODEV
