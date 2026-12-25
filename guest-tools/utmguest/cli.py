"""Command line entry point for the standalone zipapp or the source tree."""
import argparse
import logging
import os
import signal
import sys
import termios

from . import __version__, device, local
from .agent import validate
from .session import session
from .wire import MAX_TEXT


def build_parser():
    p = argparse.ArgumentParser(prog='utm-guest', description='Experimental FreeBSD guest tools for UTM/QEMU')
    p.add_argument('--version', action='version', version=__version__)
    sub = p.add_subparsers(dest='action', required=True)
    sub.add_parser('doctor', help='read-only device and environment checks')
    probe = sub.add_parser('probe', help='test SPICE capabilities without exchanging clipboard text')
    probe.add_argument('--timeout', type=int, default=8, metavar='SECONDS')
    run = sub.add_parser('run', help='run a foreground clipboard session, Ctrl-C to stop')
    run.add_argument('--backend', choices=['cli', 'x11'], default='cli')
    start = sub.add_parser('start', help='start a background FreeBSD X11 session')
    start.add_argument('--open-as-root', action='store_true',
                       help='if needed, use su only to open the named SPICE port')
    for action in (run, start):
        action.add_argument('--spice-fd', type=int, help=argparse.SUPPRESS)
    sub.add_parser('stop', help='ask this account’s agent to close the channel and exit')
    for sp in (probe, run):
        sp.add_argument('--device', default=device.SPICE, help='SPICE tty (default: %(default)s)')
        sp.add_argument('--verbose', action='store_true', help='log SPICE message IDs and lengths')
    sub.add_parser('status', help='show current SPICE capabilities and owner')
    sub.add_parser('copy', help='offer UTF-8 text from stdin to the host')
    paste = sub.add_parser('paste', help='print cached text to stdout')
    paste.add_argument('--raw', action='store_true', help='allow terminal control characters even on a tty')
    sub.add_parser('clear', help='forget the clipboard cache and release a guest-owned offer')
    return p


def stop(signum, frame):
    raise KeyboardInterrupt


def main():
    args = build_parser().parse_args()
    logging.basicConfig(level=logging.DEBUG if getattr(args, 'verbose', False) else logging.INFO,
                        format='%(levelname)s %(message)s')
    os.umask(0o077)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    try:
        if args.action == 'doctor':
            device.doctor()
        elif args.action == 'probe':
            if not 1 <= args.timeout <= 120:
                raise ValueError('--timeout must be 1..120')
            session(args.device, probe=True, timeout=args.timeout)
        elif args.action == 'run':
            session(args.device if args.spice_fd is None else args.spice_fd, args.backend)
        elif args.action == 'start':
            from .launcher import start
            start(args.open_as_root, args.spice_fd)
        elif args.action == 'stop':
            local.command(b'Q')
        elif args.action == 'status':
            sys.stdout.buffer.write(local.command(b'S'))
        elif args.action == 'copy':
            data = validate(sys.stdin.buffer.read(MAX_TEXT + 1))
            local.command(b'C', data)
        elif args.action == 'clear':
            local.command(b'X')
        elif args.action == 'paste':
            data = validate(local.command(b'P'))
            if (sys.stdout.isatty() and not args.raw and any(
                    not c.isprintable() and c not in '\n\t' for c in data.decode('utf-8'))):
                raise ValueError('control characters: redirect to a file or inspect with hexdump')
            sys.stdout.buffer.write(data)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, termios.error) as exc:
        print(f'utm-guest: {exc}', file=sys.stderr)
        return 1
    return 0
