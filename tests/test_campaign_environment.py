import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lpbench.cli import campaign_environment


class CampaignEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.venv = Path(self.tmp.name) / 'venv'
        self.exe = '/example/python3.13'
        self.env = {'PATH': '/example'}
        self.py = str(self.venv / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python'))

    @patch('lpbench.cli.command')
    @patch('lpbench.cli.shutil.which', return_value='/example/uv')
    def test_auto_prefers_uv_without_ensurepip(self, which, command):
        py, install = campaign_environment(self.exe, self.venv, 'auto', self.env)
        self.assertEqual(py, self.py)
        command.assert_called_once_with(['/example/uv', 'venv', '--python', self.exe,
                                         '--no-python-downloads', str(self.venv)], env=self.env)
        self.assertEqual(install, ['/example/uv', 'pip', 'install', '--python', self.py,
                                   '--no-python-downloads'])

    @patch('lpbench.cli.command')
    @patch('lpbench.cli.shutil.which', return_value=None)
    def test_auto_without_uv(self, which, command):
        py, install = campaign_environment(self.exe, self.venv, 'auto', self.env)
        command.assert_called_once_with([self.exe, '-m', 'venv', str(self.venv)], env=self.env)
        self.assertEqual(install, [py, '-m', 'pip', 'install'])

    @patch('lpbench.cli.command')
    @patch('lpbench.cli.shutil.which', return_value='/example/uv')
    def test_explicit_pip(self, which, command):
        py, install = campaign_environment(self.exe, self.venv, 'pip', self.env)
        which.assert_not_called()
        command.assert_called_once_with([self.exe, '-m', 'venv', str(self.venv)], env=self.env)
        self.assertEqual(install, [py, '-m', 'pip', 'install'])

    @patch('lpbench.cli.shutil.which', return_value=None)
    def test_explicit_uv_missing(self, which):
        with self.assertRaisesRegex(ValueError, 'requires uv on PATH'):
            campaign_environment(self.exe, self.venv, 'uv', self.env)

    @patch('lpbench.cli.command', side_effect=subprocess.CalledProcessError(1, ['python', '-m', 'venv']))
    def test_pip_failure_is_actionable(self, command):
        with self.assertRaisesRegex(RuntimeError, 'ensurepip.*installer uv'):
            campaign_environment(self.exe, self.venv, 'pip', self.env)


if __name__ == '__main__':
    unittest.main()
