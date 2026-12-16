"""project-open, workspace-edit and project-terminal fail the cli_ui way (loaded on failure only)."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

LIB = Path(__file__).resolve().parents[1] / 'lib'


class CliEntryTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'bin').mkdir()
        self.env = dict(os.environ, PATH=f"{self.root / 'bin'}:{os.environ['PATH']}",
                        XDG_CACHE_HOME=str(self.root / 'cache'), WORKSPACE_UI='plain')

    def fake_workspace_project(self, code, stdout='', stderr=''):
        script = self.root / 'bin/workspace-project'
        script.write_text(f"#!/bin/sh\nprintf '%s' '{stdout}'\nprintf '%s' '{stderr}' >&2\nexit {code}\n")
        script.chmod(0o755)

    def open(self, *args, prelude='pass'):
        """Run project_open.py as __main__, after `prelude` (e.g. a patched dependency)."""
        code = (f'import runpy, sys; sys.argv = ["project-open", *{list(args)!r}]; {prelude}; '
                f'runpy.run_path({str(LIB / "project_open.py")!r}, run_name="__main__")')
        return subprocess.run([sys.executable, '-c', code], cwd=LIB, env=self.env,
                              capture_output=True, text=True, timeout=20)

    def test_unknown_and_ambiguous_projects_get_hints_without_usage(self):
        self.fake_workspace_project(1)
        result = self.open('nothing-like-this')
        self.assertEqual((result.returncode, result.stdout), (2, ''), result.stderr)
        self.assertEqual(result.stderr, "project-open: No project matches 'nothing-like-this'.\n"
                                        "hint: project-open --list shows every project\n")
        self.fake_workspace_project(2, stderr="Ambiguous query p, matches 2 projects:\n - A (~/a)\n - B (~/b)")
        result = self.open('p')
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stderr, "- A (~/a)\n- B (~/b)\n"
                                        "project-open: Ambiguous query p, matches 2 projects.\n"
                                        "hint: pass the project ID or alias\n")

    def test_unexpected_errors_and_interrupts_never_print_tracebacks(self):
        self.fake_workspace_project(0, stdout='{}')
        result = self.open('p', prelude='import json; json.loads = lambda *a, **k: 1 / 0')
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('Traceback', result.stderr)
        self.assertTrue(result.stderr.startswith('project-open: unexpected ZeroDivisionError: division by zero'))
        logs = list((self.root / 'cache/workspace-cli').glob('project-open-*.log'))
        self.assertEqual(len(logs), 1)
        self.assertIn('ZeroDivisionError', logs[0].read_text())
        interrupt = 'import json\ndef stop(*a, **k): raise KeyboardInterrupt\njson.loads = stop'
        result = self.open('p', prelude=f'exec({interrupt!r})')
        self.assertEqual((result.returncode, result.stderr), (130, 'project-open: interrupted\n'))

    def test_expected_errors_keep_their_message(self):
        for script, prog, args in [('workspace_edit.py', 'workspace-edit', ['status', '--project', '/nonexistent']),
                                   ('project_workspace.py', 'project-terminal', ['toggle', '--project', '/nonexistent'])]:
            with self.subTest(prog=prog):
                result = subprocess.run([sys.executable, str(LIB / script), *args], env=self.env,
                                        capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertTrue(result.stderr.startswith(f'{prog}: '), result.stderr)
                self.assertNotIn('Traceback', result.stderr)


if __name__ == '__main__':
    unittest.main()
