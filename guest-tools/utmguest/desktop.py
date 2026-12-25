"""Small, unprivileged desktop adapters. Clipboard data travels only on pipes."""

import logging
import os
import selectors
import shutil
import subprocess
import time

from .x11watch import SelectionMonitor, Unavailable

log = logging.getLogger('utm-guest')

_LIMIT = 1024 * 1024
_TIMEOUT = 1.5


def _program(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise RuntimeError(f"{name} not found in PATH")
    return path


def _spawn(argv: list[str], *, writing: bool = False) -> subprocess.Popen:
    try:
        return subprocess.Popen(
            argv, bufsize=0, close_fds=True, stderr=subprocess.DEVNULL,
            stdin=subprocess.PIPE if writing else subprocess.DEVNULL,
            stdout=subprocess.DEVNULL if writing else subprocess.PIPE,
        )
    except OSError as exc:
        raise RuntimeError(f"cannot start {argv[0]}: {exc}") from exc


def _stop(process: subprocess.Popen | None) -> None:
    if process is not None and process.poll() is None:
        process.kill()
        process.wait()


def _pipe(stream, data: bytes | None, deadline: float) -> bytes | None:
    """Read to EOF with a strict size cap, or send all data to the owner."""
    fd = stream.fileno()
    os.set_blocking(fd, False)
    result = bytearray()
    pending = memoryview(data) if data is not None else None
    with selectors.DefaultSelector() as selector:
        event = selectors.EVENT_READ if data is None else selectors.EVENT_WRITE
        selector.register(fd, event)
        while pending is None or pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise TimeoutError("desktop helper timed out")
            try:
                if pending is not None:
                    pending = pending[os.write(fd, pending):]
                else:
                    block = os.read(fd, min(65536, _LIMIT + 1 - len(result)))
                    if not block:
                        return bytes(result)
                    result.extend(block)
                    if len(result) > _LIMIT:
                        return None
            except BlockingIOError:
                continue
    return None


def _capture(argv: list[str]) -> bytes | None:
    process = _spawn(argv)
    deadline = time.monotonic() + _TIMEOUT
    try:
        with process.stdout:
            data = _pipe(process.stdout, None, deadline)
        if data is not None and process.wait(timeout=max(0, deadline - time.monotonic())) == 0:
            return data
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        _stop(process)
    return None


def _is_text(data: bytes) -> bool:
    if len(data) > _LIMIT or b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


class Clipboard:
    """Plain UTF-8 text in CLIPBOARD. Call close() when leaving the session."""

    def __init__(self, backend: str):
        self._owner = None
        self._watcher = None
        self.event_fd = None
        self.reliable_empty = False
        if backend == "x11":
            if not os.getenv("DISPLAY"):
                raise RuntimeError("X11 requires DISPLAY")
            base = [_program("xclip"), "-selection", "clipboard", "-target", "UTF8_STRING"]
            self._read = base + ["-out"]
            self._write = base + ["-in", "-quiet"]
            try:
                self._watcher = SelectionMonitor()
            except Unavailable as exc:
                log.warning("%s, using periodic X11 clipboard checks", exc)
            else:
                self.reliable_empty = True
                self.event_fd = self._watcher.fd
                log.info("Watching X11 CLIPBOARD via XFIXES on %s", os.environ["DISPLAY"])
        else:
            raise RuntimeError("expected x11 clipboard backend")

    def changed(self) -> bool:
        return self._watcher is None or self._watcher.changed()

    @property
    def has_selection_owner(self) -> bool:
        return self._watcher is not None and bool(self._watcher.owner)

    def read(self) -> bytes | None:
        if self._owner is not None and self._owner.poll() is not None:
            self._owner = None
        if self._watcher is not None and not self._watcher.owner:
            return None
        data = _capture(self._read)
        if data is None and self._watcher is not None:
            # There is a selection owner. A failed transfer does not prove
            # that the clipboard was cleared. Preserve the previous baseline.
            raise RuntimeError("could not read X11 selection")
        return data if data is not None and _is_text(data) else None

    def write(self, data: bytes) -> None:
        if not _is_text(data):
            raise RuntimeError("expected UTF-8 text without NUL, up to 1 MiB")
        # A clipboard owner may have to serve selection requests until another
        # application takes over. Keep it in the foreground and reap it ourselves.
        owner = _spawn(self._write, writing=True)
        try:
            with owner.stdin:
                _pipe(owner.stdin, data, time.monotonic() + _TIMEOUT)
            try:
                code = owner.wait(timeout=0.05)
            except subprocess.TimeoutExpired:
                code = None
            if code:
                raise RuntimeError(f"{self._write[0]} failed with status {code}")
            self.close()
            self._owner = owner
        except BaseException as exc:
            _stop(owner)
            if isinstance(exc, OSError):
                raise RuntimeError(f"clipboard write failed: {exc}") from exc
            raise

    def close(self) -> None:
        _stop(self._owner)
        self._owner = None

    def shutdown(self) -> None:
        self.close()
        if self._watcher is not None:
            self._watcher.close()
            self._watcher = None
            self.event_fd = None
