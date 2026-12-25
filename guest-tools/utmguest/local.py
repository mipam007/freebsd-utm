"""Private, local CLI endpoint for an agent in the same login account."""
import contextlib
import fcntl
import os
import socket
import stat
from pathlib import Path
from time import monotonic

from .wire import MAX_TEXT


def directory(create=False):
    path = Path.home() / '.utm-guest'
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & 0o077:
        raise PermissionError(f'expected your own private directory with mode 0700: {path}')
    return path


@contextlib.contextmanager
def listener():
    base = directory(True)
    path = base / 'clipboard.sock'
    # Serialize startup and stale socket recovery after an unclean exit.
    with (base / 'session.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('another utm-guest session is running') from None
        if path.is_socket():
            saved = path.lstat()
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(1)
                try:
                    probe.connect(str(path))
                except ConnectionRefusedError:
                    if stat.S_ISSOCK(saved.st_mode) and os.path.samestat(saved, path.lstat()):
                        path.unlink()
                else:
                    raise RuntimeError('another utm-guest session is running')
        with _bind(path) as server:
            yield server


@contextlib.contextmanager
def _bind(path):
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
        bound = path.lstat()
        try:
            path.chmod(0o600)
            server.listen(4)
            server.setblocking(False)
            yield server
        finally:
            with contextlib.suppress(FileNotFoundError):
                if os.path.samestat(bound, path.lstat()):
                    path.unlink()


def _read(sock):
    # Both sides signal end of message via shutdown(SHUT_WR) or close().
    # A slow writer must not keep the tty reader busy by trickling one byte
    # just before each socket timeout. Budget the whole message instead.
    timeout = sock.gettimeout()
    deadline = monotonic() + (6.0 if timeout is None else timeout)
    buf = bytearray()
    try:
        while len(buf) <= MAX_TEXT + 1:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError('local socket read deadline exceeded')
            sock.settimeout(remaining)
            part = sock.recv(min(16384, MAX_TEXT + 2 - len(buf)))
            if not part:
                return bytes(buf)
            buf.extend(part)
        raise ValueError('message exceeds the limit')
    finally:
        sock.settimeout(timeout)


def command(op, data=b''):
    try:
        path = directory() / 'clipboard.sock'
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(6)
            sock.connect(str(path))
            sock.sendall(op + data)
            sock.shutdown(socket.SHUT_WR)
            result = _read(sock)
    except (FileNotFoundError, ConnectionRefusedError):
        raise RuntimeError('no local session, start utm-guest run first') from None
    if not result or result[0:1] != b'+':
        raise RuntimeError(result[1:].decode('utf-8', 'replace') or 'invalid agent reply')
    return result[1:]


def serve_one(server, agent):
    try:
        sock, _ = server.accept()
    except (BlockingIOError, ConnectionAbortedError):
        return
    with sock, contextlib.suppress(OSError):
        sock.settimeout(1)
        try:
            msg = _read(sock)
            result = b''
            if msg == b'S':
                mode = 'x11' if agent.desktop else 'cli'
                result = (agent.report() + f' backend={mode} pid={os.getpid()}\n').encode()
            elif msg == b'Q':
                sock.sendall(b'+')
                return True
            elif msg[:1] == b'C':
                agent.copy(msg[1:])
            elif msg == b'P':
                if agent.value is None:
                    raise RuntimeError('no text ready, copy text again after the handshake')
                result = agent.value
            elif msg == b'X':
                agent.clear()
            else:
                raise ValueError('unknown local command')
        except (ValueError, RuntimeError) as exc:
            sock.sendall(b'-' + str(exc).encode())
        else:
            sock.sendall(b'+' + result)
