"""Exercise the portable installer under a disposable HOME."""
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wire


class InstallTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='wire test ')
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.env = dict(HOME=str(self.home),PATH=os.environ['PATH'])
        self.root = Path(__file__).resolve().parent

    def run_script(self, name='install', ok=True):
        result = subprocess.run(['sh',str(self.root/(name+'.sh'))],env=self.env,
                                cwd=self.home,text=True,capture_output=True)
        self.assertEqual(result.returncode==0,ok,result.stderr)

    def test_install(self):
        self.run_script()
        self.run_script()
        for app in ('.codex','.claude'):
            skill = self.home/app/'skills/agent-wire/SKILL.md'
            self.assertIn('name: agent-wire',skill.read_text())
        for name in ('claude-queue','codex-queue'):
            subprocess.run([self.home/'.local/bin'/name,'--help'],env=self.env,
                           cwd=self.home,check=True,capture_output=True)
        self.run_script('uninstall')
        self.assertFalse((self.home/'.local/bin/claude-queue').is_symlink())
        self.assertFalse((self.home/'.claude/skills/agent-wire').is_symlink())
        self.run_script()

    def test_custom_paths(self):
        self.env.update(CODEX_HOME=str(self.home/'cx'),CLAUDE_CONFIG_DIR=str(self.home/'cl'))
        self.run_script()
        for sub in ('cx','cl'):
            self.assertTrue((self.home/sub/'skills/agent-wire/SKILL.md').is_file())

    def test_collision(self):
        path=self.home/'.local/bin/codex-queue'
        path.parent.mkdir(parents=True)
        path.write_text('original')
        self.run_script(ok=False)
        self.assertEqual(path.read_text(),'original')
        self.assertFalse((self.home/'.local/bin/claude-queue').exists())

    def test_peer_credentials(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
            with socket.socket(socket.AF_UNIX) as server, socket.socket(socket.AF_UNIX) as client:
                server.bind(tmp+'/s')
                server.listen()
                client.connect(tmp+'/s')
                peer,_ = server.accept()
                with peer:
                    self.assertEqual(wire.peer_identity(client),(os.getpid(),os.geteuid()))

    def test_darwin_api(self):
        from unittest.mock import Mock
        sock=Mock()
        sock.getsockopt.return_value=42
        sock.fileno.return_value=7
        def fill(fd,uid,gid):
            self.assertEqual(fd,7)
            uid._obj.value=503
            return 0
        with patch('ctypes.CDLL') as lib, patch.object(wire.sys,'platform','darwin'):
            lib.return_value.getpeereid.side_effect=fill
            self.assertEqual(wire.peer_identity(sock),(42,503))
            sock.getsockopt.assert_called_once_with(0,2)
            lib.return_value.getpeereid.side_effect=None
            lib.return_value.getpeereid.return_value=-1
            with self.assertRaises(OSError):
                wire.peer_identity(sock)
