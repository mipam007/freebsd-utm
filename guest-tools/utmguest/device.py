"""FreeBSD virtio_console exposes the named ports as ttys."""
import contextlib
import fcntl
import logging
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
log = logging.getLogger('utm-guest')


def _open_port(path):
    target = os.path.realpath(path)
    if target == os.path.realpath(DAV):
        raise ValueError('refusing the WebDAV port')
    if target == os.path.realpath(QGA):
        raise ValueError('refusing the QEMU guest agent port')
    spice = target == os.path.realpath(SPICE)
    # TIOCEXCL prevents later opens but cannot exclude an existing reader.
    if spice and sys.platform.startswith('freebsd') and _spice_busy(target):
        raise RuntimeError(f'SPICE port already open, check fstat {target}')
    return os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK), spice


def _check_raw(fd):
    inp, out, ctrl, local, speed, _, cc = termios.tcgetattr(fd)
    if (inp & (termios.ICRNL | termios.INLCR | termios.IGNCR | termios.ISTRIP |
               termios.IXON | termios.IXOFF | termios.PARMRK)
            or out & termios.OPOST
            or local & (termios.ICANON | termios.ECHO | termios.ISIG | termios.IEXTEN)
            or ctrl & termios.CSIZE != termios.CS8
            or cc[termios.VMIN] != 1 or cc[termios.VTIME] != 0):
        raise RuntimeError('tty did not accept binary raw mode, check locked termios flags')
    log.debug('Raw tty active, input speed setting=%d', speed)


@contextlib.contextmanager
def channel(path):
    """Own a tty opened by path, or take ownership of an inherited SPICE fd."""
    inherited = isinstance(path, int)
    if inherited:
        if path < 3:
            raise ValueError('inherited SPICE descriptor must be at least 3')
        fd, spice = path, True
    else:
        fd, spice = _open_port(path)
    try:
        if inherited:
            os.set_inheritable(fd, False)
        info = os.fstat(fd)
        if not os.isatty(fd):
            raise ValueError('expected a virtio_console tty')
        if spice:
            expected = os.stat(SPICE)
            if (not stat.S_ISCHR(info.st_mode) or not stat.S_ISCHR(expected.st_mode)
                    or info.st_rdev != expected.st_rdev):
                raise ValueError('descriptor is not the SPICE tty')
        for s in (0, 1, 2):
            # A launcher may have closed a standard descriptor before open().
            if s != fd and os.isatty(s) and info.st_rdev == os.fstat(s).st_rdev:
                raise ValueError('refusing to change the current terminal')
        if inherited:
            if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDWR:
                raise ValueError('SPICE descriptor requires read and write access')
            os.set_blocking(fd, False)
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
        # FreeBSD tty_watermarks sizes the input queue from c_ispeed.
        # Increase headroom for bursts on virtio_console (FreeBSD PR 299244).
        speed = getattr(termios, 'B115200', None)
        if spice and sys.platform.startswith('freebsd') and speed and max(attrs[4:6]) <= speed:
            attrs[4] = attrs[5] = speed
        fcntl.ioctl(fd, termios.TIOCEXCL)
        try:
            # TCSAFLUSH could discard the first message from a connected host.
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            try:
                _check_raw(fd)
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
