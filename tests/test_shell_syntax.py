"""Check each launcher in local tests, release checks and CI."""
from pathlib import Path
import subprocess
import unittest


class ShellSyntaxTest(unittest.TestCase):
    def test_bash_syntax(self):
        root = Path(__file__).resolve().parents[1]
        for path in ('paper', 'project-open', 'project-terminal', 'workspace-edit', 'lib/create.sh'):
            with self.subTest(path=path):
                subprocess.run(['bash', '-n', root / path], check=True)
