"""Exercise the macOS smoke check with synthetic clipboard commands only."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'macos-check.sh'


class MacCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.helper('uuidgen', 'echo aabb-1234')
        self.helper('sleep', ':')
        self.helper('timeout', 'shift; exec "$@"')
        self.helper('pbcopy', '[ "$(cat)" = "Mac aabb-1234 žluťoučký kůň" ]')
        self.helper('pbpaste', '''
if [ "$MODE" = reverse ]; then echo SECRET; exit; fi
printf 'FreeBSD aabb-1234 česká řeka'
''')
        self.helper('ssh', '''
[ "$*" = "-x -T mipam@vm env DISPLAY=:0 /bin/sh -s" ]
mkdir "$STUBS/one-ssh-call"
exec env DISPLAY=:0 /bin/sh -s
''')
        self.helper('xclip', '''
[ "$DISPLAY" = :0 ]
case "$*" in
    '-selection clipboard -target UTF8_STRING -out')
        if [ "$MODE" = forward ]; then echo SECRET; exit; fi
        printf 'Mac aabb-1234 žluťoučký kůň' ;;
    '-selection clipboard -target UTF8_STRING -in')
        [ "$(cat)" = "FreeBSD aabb-1234 česká řeka" ]
        [ "$MODE" != writefail ] ;;
    *) exit 99 ;;
esac
''')

    def helper(self, name, body):
        path = self.root / name
        path.write_text('#!/bin/sh\nset -eu\n' + body + '\n', encoding='utf-8')
        path.chmod(0o700)

    def check(self, mode, target='mipam@vm'):
        result = subprocess.run(
            ['/bin/sh', str(SCRIPT), target], capture_output=True, timeout=8,
            encoding='utf-8', env={'MODE': mode, 'STUBS': str(self.root),
                                   'PATH': f'{self.root}:/usr/bin:/bin'})
        self.assertNotIn('SECRET', result.stdout + result.stderr)
        return result

    def test_roundtrip(self):
        r = self.check('ok')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('obou schránek', r.stdout)
        self.assertIn('Mac → FreeBSD OK', r.stdout)
        self.assertIn('FreeBSD → Mac OK', r.stdout)

    def test_no_forward_sync(self):
        r = self.check('forward')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('Mac → FreeBSD selhalo', r.stderr)

    def test_no_reverse_sync(self):
        r = self.check('reverse')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('FreeBSD → Mac selhalo', r.stderr)

    def test_guest_write_error(self):
        r = self.check('writefail')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('Zápis', r.stderr)

    def test_no_ssh_options_or_shell_injection(self):
        for target in ('-V', 'mipam@vm;echo', 'mipam@vm /bin/sh'):
            self.assertEqual(self.check('ok', target).returncode, 2)
        self.helper('uuidgen', "echo '123;echo SECRET'")
        self.assertEqual(self.check('ok').returncode, 1)
        self.assertFalse((self.root / 'one-ssh-call').exists())
