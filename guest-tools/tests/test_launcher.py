"""Exercise startup checks without invoking su, opening a device or running an agent."""
import shlex
import unittest
from unittest.mock import Mock, patch

from utmguest import launcher


class LauncherTests(unittest.TestCase):
    def test_isolated_helper_drops_root_before_launch(self):
        args = launcher.su_command(1001, ':0', '/home/test/repo/utm-guest')
        self.assertEqual(args[:4], ['/usr/bin/su', '-l', 'root', '-c'])
        command = shlex.split(args[4])
        self.assertEqual(command[:5], ['exec', '/usr/local/bin/python3', '-I', '-S', '-c'])
        self.assertEqual(command[6:], ['1001', ':0', '/home/test/repo/utm-guest'])
        # Use fake system modules. No actual privilege or device operations.
        system, pwd, sys = Mock(), Mock(), Mock()
        sys.argv = ['-c'] + command[6:]
        sys.executable = '/usr/local/bin/python3'
        pwd.getpwuid.return_value = Mock(pw_uid=1001, pw_gid=1002, pw_name='test', pw_dir='/home/test')
        system.open.return_value = 5
        system.O_RDWR, system.O_NOCTTY, system.O_NONBLOCK = 2, 4, 8
        system.getuid.return_value = system.geteuid.return_value = 1001
        modules = {'os': system, 'pwd': pwd, 'sys': sys}
        exec(command[5], {'__builtins__': {'__import__': lambda name, *a: modules[name],
                                            'str': str, 'int': int}})
        self.assertEqual([c[0] for c in system.mock_calls],
                         ['open','initgroups','setgid','setuid','geteuid','getuid',
                          'chdir','set_inheritable','execve'])
        system.open.assert_called_once_with('/dev/vtcon/com.redhat.spice.0', 14)
        system.setuid.assert_called_once_with(1001)
        self.assertEqual(system.execve.call_args.args[1][-3:], ['start', '--spice-fd', '5'])
        self.assertEqual(system.execve.call_args.args[2]['DISPLAY'], ':0')

    def test_su_rejects_unsafe_arguments(self):
        for args in [(0, ':0', '/a'), (1, ':0;echo', '/a'), (1, ':0', "/a'b"),
                     (1, 'other:0', '/a'), (1, ':0', '/a\n')]:
            with self.assertRaises(ValueError):
                launcher.su_command(*args)

    def test_wait_for_our_handshake(self):
        waiting = b'Waiting for SPICE capabilities backend=x11 pid=42'
        ready = b'SPICE peer=0x60 clipboard-by-demand=yes backend=x11 pid=42'
        process = Mock(pid=42)
        process.poll.return_value = None
        with patch.object(launcher.local, 'command', side_effect=[RuntimeError(), waiting, ready]), \
                patch.object(launcher.time, 'sleep'):
            self.assertEqual(launcher.wait_ready(process), ready)
        with self.assertRaisesRegex(RuntimeError, 'another agent'):
            launcher.check_ready(ready, 7)
        with self.assertRaisesRegex(RuntimeError, 'did not negotiate'):
            launcher.check_ready(ready.replace(b'yes', b'no'))
        with self.assertRaisesRegex(RuntimeError, 'different session'):
            launcher.check_ready(ready.replace(b'x11', b'cli'))
        with self.assertRaises(TimeoutError):
            launcher.wait_ready(process, seconds=0)
