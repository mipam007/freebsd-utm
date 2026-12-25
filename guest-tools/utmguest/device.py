"""FreeBSD virtio_console exposes the named ports as ttys."""
import contextlib
import fcntl
import os
import platform
import shutil
import stat
import subprocess
import sys
import termios
from pathlib import Path

SPICE = '/dev/vtcon/com.redhat.spice.0'
DAV = '/dev/vtcon/org.spice-space.webdav.0'
QGA = '/dev/vtcon/org.qemu.guest_agent.0'


@contextlib.contextmanager
def channel(path):
    if os.path.realpath(path) == os.path.realpath(DAV):
        raise ValueError('refusing the WebDAV port')
    if os.path.realpath(path) == os.path.realpath(QGA):
        raise ValueError('refusing the QEMU guest agent port')
    fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        if not os.isatty(fd):
            raise ValueError('expected a virtio_console tty')
        for s in (0, 1, 2):
            # A launcher may have closed a standard descriptor before open().
            if s != fd and os.isatty(s) and os.fstat(fd).st_rdev == os.fstat(s).st_rdev:
                raise ValueError('refusing to change the current terminal')
        # Refuse further opens while the session owns this tty. Leave the
        # channel untouched on platforms where exclusive access fails.
        original = termios.tcgetattr(fd)
        attrs = termios.tcgetattr(fd)
        attrs[0] = attrs[1] = attrs[3] = 0
        attrs[2] &= ~(termios.CSIZE | termios.PARENB |
                      getattr(termios, 'CRTSCTS', 0))
        attrs[2] |= termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[6][termios.VMIN] = 1
        attrs[6][termios.VTIME] = 0
        fcntl.ioctl(fd, termios.TIOCEXCL)
        try:
            # TCSAFLUSH could discard the first message from a connected host.
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            try:
                yield fd
            finally:
                with contextlib.suppress(OSError, termios.error):
                    termios.tcsetattr(fd, termios.TCSANOW, original)
        finally:
            with contextlib.suppress(OSError):
                fcntl.ioctl(fd, termios.TIOCNXCL)
    finally:
        os.close(fd)


def _spice_busy(target):
    """Best-effort FreeBSD snapshot. fstat can only see accessible processes."""
    try:
        result = subprocess.run(
            ['/usr/bin/fstat', target], stdin=subprocess.DEVNULL,
            capture_output=True, timeout=2, env={'LC_ALL': 'C'},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = result.stdout.splitlines()
    if result.returncode or not lines or lines[0].split()[:3] != [b'USER', b'CMD', b'PID']:
        return None
    if any(line.strip() for line in lines[1:]):
        return True
    return None if result.stderr.strip() else False


def doctor():
    print('System:', platform.system(), platform.release(), platform.machine())
    print('Python:', sys.version.split()[0], 'UID:', os.geteuid())
    freebsd = sys.platform.startswith('freebsd')
    if not freebsd:
        print('This build targets FreeBSD. Results on other systems are diagnostic only.')
    can_probe = False
    for path in (SPICE, DAV, QGA):
        try:
            s = os.stat(path)
        except OSError as exc:
            print(path, exc.strerror)
            continue
        target = os.path.realpath(path)
        rights = ('r' if os.access(path, os.R_OK) else '-') + ('w' if os.access(path, os.W_OK) else '-')
        print(path, '->', target, stat.filemode(s.st_mode),
              f'uid={s.st_uid} gid={s.st_gid}', rights)
        if path != SPICE:
            continue
        if not stat.S_ISCHR(s.st_mode):
            print('SPICE path does not point to a character device.')
            continue
        can_probe = rights == 'rw'
        if not can_probe:
            print('SPICE requires read and write access for the current user on', target)
        if freebsd:
            busy = _spice_busy(target)
            if busy:
                can_probe = False
                print('SPICE port already open. Check the owner before probing: fstat', target)
            elif busy is None:
                print('SPICE usage unknown. Check with fstat', target)
            else:
                print('No open SPICE descriptor visible to the current user.')
    print('TTY candidates:', ' '.join(sorted(p.name for p in Path('/dev').glob('ttyV*'))) or '-')
    display = os.getenv('DISPLAY')
    print(f'Desktop: DISPLAY={display!r}')
    if not display:
        print('For --backend x11, start the agent inside X11. Probe and CLI work without DISPLAY.')
    print('xclip', 'found' if shutil.which('xclip') else 'absent (required for X11)')
    if not os.path.exists(SPICE):
        print('Check UTM Clipboard Sharing and the FreeBSD virtio_console driver.')
    print('No channel opened.')
    if can_probe:
        print('Use probe to test the SPICE handshake.')
