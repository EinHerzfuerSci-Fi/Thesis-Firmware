"""
A stand-in for drivers.sd that keeps the "card" in a temporary directory.

Mirrors the two functions storage.py calls on the driver. Failures are
injected by setting an errno on the instance; the next matching call raises
OSError with it, like the real driver does when the card misbehaves.
"""

import builtins
import errno
import os


class FakeSdDriver:
    """In-memory replacement for the drivers.sd module."""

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


class FakeFlash:
    """
    The Pico's internal LittleFS, reduced to the two buffer halves.

    The halves live in a temporary directory. install() points storage's
    LOG_FLASH_BUFFER_PATHS there and routes storage's open() and os.remove
    for those two paths through this object, so a test can make flash fail
    per operation by setting an errno: fail_open (any open), fail_write,
    fail_read (read and readline) or fail_remove. torn_write writes the
    first half of the data and then raises, like a reset mid-append.
    """

    def __init__(self, root: str):
        os.makedirs(root, exist_ok=True)
        self.paths = (
            os.path.join(root, "buf_a.jsonl"),
            os.path.join(root, "buf_b.jsonl"),
        )
        self.fail_open: int | None = None
        self.fail_write: int | None = None
        self.fail_read: int | None = None
        self.fail_remove: int | None = None
        self.torn_write = False
        self.writes = 0

    def install(self, monkeypatch, module) -> None:
        monkeypatch.setattr(module, "LOG_FLASH_BUFFER_PATHS", self.paths)
        real_open = builtins.open
        real_remove = os.remove

        def flash_open(path, mode="r", *args, **kwargs):
            if path not in self.paths:
                return real_open(path, mode, *args, **kwargs)
            if self.fail_open is not None:
                raise OSError(self.fail_open, os.strerror(self.fail_open))
            return FlashFile(real_open(path, mode, *args, **kwargs), self)

        def flash_remove(path):
            if path in self.paths and self.fail_remove is not None:
                raise OSError(self.fail_remove, os.strerror(self.fail_remove))
            real_remove(path)

        monkeypatch.setattr(module, "open", flash_open, raising=False)
        monkeypatch.setattr(module.os, "remove", flash_remove)

    def text(self, index: int) -> str:
        """One half's content, "" if the file does not exist."""
        try:
            with open(self.paths[index]) as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def lines(self, index: int) -> list[str]:
        return self.text(index).splitlines()

    def size(self, index: int) -> int:
        return len(self.text(index).encode())

    def exists(self, index: int) -> bool:
        return os.path.exists(self.paths[index])


class FlashFile:
    """A file on FakeFlash; raises as its FakeFlash says."""

    def __init__(self, inner, flash: FakeFlash):
        self._inner = inner
        self._flash = flash

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def _check(self, errno_code: int | None) -> None:
        if errno_code is not None:
            raise OSError(errno_code, os.strerror(errno_code))

    def write(self, data):
        self._check(self._flash.fail_write)
        if self._flash.torn_write:
            self._inner.write(data[: len(data) // 2])
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        self._flash.writes += 1
        return self._inner.write(data)

    def read(self, *args):
        self._check(self._flash.fail_read)
        return self._inner.read(*args)

    def readline(self):
        self._check(self._flash.fail_read)
        return self._inner.readline()

    def close(self):
        return self._inner.close()


EIO = errno.EIO
ENODEV = errno.ENODEV
ENOSPC = errno.ENOSPC
EACCES = errno.EACCES
EBUSY = errno.EBUSY
EMFILE = errno.EMFILE
