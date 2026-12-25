"""Start the agent as the desktop user. Never change device ownership or mode."""
import contextlib
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

from . import device, local

# su accepts a command for root's login shell. Only a fixed, isolated Python
# snippet and strictly validated arguments cross that boundary. No code from
# the checkout is imported by the privileged interpreter. The tty descriptor
# is the only resource kept across the permanent switch back to the X11 user.
_OPEN = (
    'import os,pwd,sys; '
    'p=pwd.getpwuid(int(sys.argv[1])); '
    'assert p.pw_uid>0; '
    'fd=os.open("/dev/vtcon/com.redhat.spice.0",os.O_RDWR|os.O_NOCTTY|os.O_NONBLOCK); '
    'os.initgroups(p.pw_name,p.pw_gid); '
    'os.setgid(p.pw_gid); os.setuid(p.pw_uid); '
    'assert os.geteuid()==os.getuid()==p.pw_uid; '
    'os.chdir(p.pw_dir); os.set_inheritable(fd,True); '
    'env={"HOME":p.pw_dir,"USER":p.pw_name,"DISPLAY":sys.argv[2],'
    '"PATH":"/usr/local/bin:/usr/bin:/bin","LANG":"C.UTF-8"}; '
    'os.execve(sys.executable,[sys.executable,sys.argv[3],"start","--spice-fd",str(fd)],env)'
)


def su_command(uid, display, app):
    if not isinstance(uid, int) or uid <= 0 or not re.fullmatch(r':[0-9]+(?:\.[0-9]+)?', display):
        raise ValueError('expected an unprivileged user and a local display such as :0')
    if not re.fullmatch(r'/[A-Za-z0-9_./+-]+', app):
        raise ValueError('use a checkout path without spaces or shell metacharacters')
    command = f"exec /usr/local/bin/python3 -I -S -c '{_OPEN}' {uid} {display} {app}"
    return ['/usr/bin/su', '-l', 'root', '-c', command]


def check_ready(status, pid=None):
    fields = status.split()
    if pid is not None and f'pid={pid}'.encode() not in fields:
        raise RuntimeError('another agent owns the local control socket')
    if b'backend=x11' not in fields:
        raise RuntimeError('a different session is running, check utm-guest status')
    if b'clipboard-by-demand=no' in fields:
        raise RuntimeError('host did not negotiate clipboard support, check UTM Sharing')
    return b'clipboard-by-demand=yes' in fields


def wait_ready(process, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f'agent exited with status {process.returncode}')
        try:
            status = local.command(b'S')
        except RuntimeError:
            pass  # The socket is not bound yet.
        else:
            if check_ready(status, process.pid):
                return status
        time.sleep(0.2)
    raise TimeoutError('no clipboard handshake, check Clipboard Sharing and the SPICE port')


def start(open_as_root=False, fd=None):
    if not sys.platform.startswith('freebsd') or os.geteuid() == 0:
        raise RuntimeError('start must run as your desktop user on FreeBSD')
    if fd is not None:
        if fd < 3:
            raise ValueError('invalid inherited descriptor')
        os.set_inheritable(fd, False)
    display = os.environ.get('DISPLAY') or ':0'
    if not shutil.which('xclip'):
        raise RuntimeError('missing xclip, install with pkg install xclip')
    app = str(Path(sys.argv[0]).resolve())
    base = local.directory(True)
    try:
        existing = local.command(b'S')
    except RuntimeError:
        pass
    else:
        if check_ready(existing):
            sys.stdout.buffer.write(existing)
            return
        raise RuntimeError('existing agent is awaiting handshake, check utm-guest status')

    if fd is None:
        if not stat.S_ISCHR(os.stat(device.SPICE).st_mode):
            raise RuntimeError('SPICE path is not a character device')
        if not os.access(device.SPICE, os.R_OK | os.W_OK):
            if not open_as_root:
                raise PermissionError('port requires access, use start --open-as-root')
            if device._spice_busy(os.path.realpath(device.SPICE)):
                raise RuntimeError('SPICE port already open, check fstat')
            args = su_command(os.getuid(), display, app)
            print('Opening only the SPICE tty via su. The agent will run as your user.', flush=True)
            os.execv(args[0], args)

    args = [sys.executable, app, 'run', '--backend', 'x11']
    if fd is not None:
        args += ['--spice-fd', str(fd)]
    log = base / 'agent.log'
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    with os.fdopen(os.open(log, flags, 0o600), 'wb') as output:
        process = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
            pass_fds=() if fd is None else (fd,), env=dict(os.environ, DISPLAY=display),
            start_new_session=True,
        )
    if fd is not None:
        os.close(fd)
    try:
        status = wait_ready(process)
    except BaseException:
        if process.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=3)
        print(f'Agent log: {log}', file=sys.stderr)
        with log.open('rb') as stream:
            sys.stderr.buffer.write(stream.read(4096))
        raise
    sys.stdout.buffer.write(status)
