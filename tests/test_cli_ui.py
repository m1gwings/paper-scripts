"""The shared terminal UI: vendored copy, people's view of paper, and unchanged plain output."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

LIB = Path(__file__).resolve().parents[1] / 'lib'
sys.path.insert(0, str(LIB))
import build  # noqa: E402
import cli_ui  # noqa: E402
import cloud  # noqa: E402
import paper_ui  # noqa: E402
import test_cloud_lifecycle  # noqa: E402
import test_workflow  # noqa: E402

CANONICAL = Path.home() / 'Projects/agents-config/terminal/cli_ui.py'


def human_ui():
    return cli_ui.UI(stream=io.StringIO(), environ={'WORKSPACE_UI': 'human', 'NO_COLOR': '1'})


class VendoredLibraryTest(unittest.TestCase):
    def test_version_and_bytes_match_the_canonical_copy(self):
        self.assertEqual(cli_ui.CLI_UI_VERSION, 1)
        if CANONICAL.exists():
            self.assertEqual((LIB / 'cli_ui.py').read_bytes(), CANONICAL.read_bytes(),
                             'lib/cli_ui.py must stay a byte-identical copy of agents-config/terminal/cli_ui.py')

    def test_paper_runtimes_vendor_the_ui(self):
        import infrastructure
        self.assertIn('cli_ui.py', infrastructure.LIBRARIES)
        self.assertIn('paper_ui.py', infrastructure.LIBRARIES)


class StepTest(unittest.TestCase):
    def setUp(self):
        self.ui = human_ui()
        patcher = patch.object(paper_ui, 'ui', self.ui)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def output(self):
        return self.ui.stream.getvalue()

    def test_success_is_one_line_and_hides_noise(self):
        code = paper_ui.step('Back up main to GitHub', ['sh', '-c', 'echo Enumerating objects; echo To github'])
        self.assertEqual(code, 0)
        final = self.output().rsplit('\r\033[2K', 1)[-1]
        self.assertRegex(final, r"^✓ Back up main to GitHub  \d")
        self.assertNotIn('Enumerating', final)

    def test_failure_shows_the_tail_and_keeps_the_exit_code(self):
        code = paper_ui.step('Publish', ['sh', '-c', 'echo " ! [rejected] main -> main (fetch first)"; exit 1'],
                             rerun='paper publish')
        self.assertEqual(code, 1)
        self.assertIn('[rejected]', self.output())
        self.assertIn('✗ Publish', self.output())
        self.assertIn('paper publish again merges it first', self.output())

    def test_credential_prompt_continues_on_the_terminal(self):
        marker = Path(self.tmp.name) / 'prompted'
        script = ('if [ "$GIT_TERMINAL_PROMPT" = 0 ]; then '
                  'echo "fatal: could not read Username for \'https://git.overleaf.com\': terminal prompts disabled"; '
                  f'exit 128; fi; touch {marker}')
        code = paper_ui.step('Fetch Overleaf', ['sh', '-c', script], interactive_git=True)
        self.assertEqual(code, 0)
        self.assertTrue(marker.exists())
        self.assertIn('Git needs your credentials', self.output())
        self.assertIn('✓ Fetch Overleaf', self.output().splitlines()[-1])

    def test_other_failures_are_not_retried(self):
        marker = Path(self.tmp.name) / 'ran'
        code = paper_ui.step('Fetch', ['sh', '-c', f'echo run >> {marker}; exit 128'], interactive_git=True)
        self.assertEqual(code, 128)
        self.assertEqual(marker.read_text(), 'run\n')


class LatexErrorsTest(unittest.TestCase):
    def test_errors_carry_file_line_and_excerpt(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / 'main.log'
            log.write_text('(./main.tex (./content/intro.tex\n'
                           './content/intro.tex:2: Undefined control sequence.\n'
                           'l.2 \\undefinedmacro\n'
                           './content/intro.tex:2:  ==> Fatal error occurred, no output PDF file produced!\n'
                           '/usr/share/texmf/x.sty:3: ignored system path\n')
            self.assertEqual(build.log_errors(log),
                             ['content/intro.tex:2: Undefined control sequence.', '  l.2 \\undefinedmacro'])

    def test_progress_names_project_files_only(self):
        text = '(./main.tex (/usr/share/texlive/article.cls) (./content/intro.tex) (main.bbl)'
        self.assertEqual(build.OPENED_FILE.findall(text), ['./main.tex', './content/intro.tex', 'main.bbl'])


class CloudProgressTest(unittest.TestCase):
    def test_people_follow_the_run_live(self):
        view = human_ui()
        state = {'polls': 0}

        def api(path, body=None):
            if path == 'repos/me/paper':
                return {'default_branch': 'main'}
            if body:
                state['title'] = 'paper-publish-' + body['inputs']['request_id']
                return None
            if '/runs?' in path:
                return {'workflow_runs': [{'id': 9, 'display_title': state['title'], 'html_url': 'https://x/9',
                                           'status': 'queued'}]}
            if path.endswith('/jobs'):
                return {'jobs': [{'name': 'publish', 'status': 'in_progress',
                                  'steps': [{'number': 1, 'name': 'Set up', 'status': 'completed'},
                                            {'number': 2, 'name': 'Publish to Overleaf', 'status': 'in_progress'}]}]}
            state['polls'] += 1
            done = state['polls'] > 1
            return {'id': 9, 'html_url': 'https://x/9', 'status': 'completed' if done else 'in_progress',
                    'conclusion': 'success' if done else None}

        stdout = io.StringIO()
        with patch.object(cloud, 'ui', view), patch.object(cloud, 'repository', return_value='me/paper'), \
                patch('sys.stdout', stdout):
            result = cloud.request('publish', 'main', 'a' * 40, api=api, sleep=lambda _: None)
        self.assertEqual(result['id'], 9)
        shown = view.stream.getvalue()
        self.assertIn('step 2/2: Publish to Overleaf', shown)
        self.assertIn('https://x/9', shown)
        self.assertIn('✓ Publish on GitHub Actions', shown)
        self.assertEqual(stdout.getvalue(), '')
        self.assertEqual(cloud.run_hint(), 'gh run watch 9 --repo me/paper, then paper sync')


class HumanPaperTest(unittest.TestCase):
    """The same Git flows, seen by a person: one line per step, today's output for agents."""
    # Borrow the throwaway repository with bare remotes, not WorkflowTest's tests.
    setUp = test_workflow.WorkflowTest.setUp
    git = test_workflow.WorkflowTest.git
    paper = test_workflow.WorkflowTest.paper
    commit = test_workflow.WorkflowTest.commit
    remote_commit = test_workflow.WorkflowTest.remote_commit

    def human(self, *args, ok=True):
        return self.paper(*args, ok=ok, env=dict(self.env, WORKSPACE_UI='human', NO_COLOR='1'))

    def test_publish_shows_one_line_per_step(self):
        self.paper('start', 'experiment')
        self.commit(self.repo, 'feature.tex', 'feature\n')
        self.remote_commit('overleaf', 'coauthor.tex', 'coauthor\n')
        output = self.human('publish')
        for label in ("1/6 Update 'master' from GitHub and Overleaf", "2/6 Reconcile 'experiment' onto 'master'",
                      "3/6 Back up 'experiment' to GitHub", "4/6 Fast-forward 'master'",
                      "5/6 Back up 'master' to GitHub", "6/6 Publish 'master' to Overleaf"):
            self.assertRegex(output, '✓ ' + label + r'  \d')
        self.assertNotIn('Fast-forward\n', output)
        self.assertNotIn('\nTo ', output)
        self.assertIn('Published successfully.', output)
        self.assertEqual(self.git('rev-parse', 'master^{tree}', cwd=self.root / 'overleaf'),
                         self.git('rev-parse', 'master^{tree}'))

    def test_conflict_names_the_next_commands(self):
        self.commit(self.repo, 'main.tex', 'local\n')
        self.remote_commit('overleaf', 'main.tex', 'remote\n')
        output = self.human('publish', ok=False)
        self.assertIn('CONFLICT', output)
        self.assertIn("✗ Update 'master' from GitHub and Overleaf", output)
        self.assertIn('git merge --continue && paper publish', output)

    def test_typo_suggests_the_command_in_both_modes(self):
        self.assertIn("✗ Unknown command 'publihs'; did you mean 'publish'?", self.human('publihs', ok=False))
        plain = self.paper('publihs', ok=False)
        self.assertTrue(plain.startswith("paper: Unknown command 'publihs'; did you mean 'publish'?\n"), plain)

    def test_errors_keep_the_plain_prefix_for_agents(self):
        (self.repo / 'dirty').write_text('dirty')
        self.assertIn('paper: Working tree is not clean.', self.paper('publish', ok=False))
        self.assertIn('✗ Working tree is not clean.', self.human('publish', ok=False))

    def test_status_summary_for_people_and_raw_view_otherwise(self):
        self.commit(self.repo, 'local.tex', 'local\n')
        self.remote_commit('overleaf', 'coauthor.tex', 'coauthor\n')
        self.git('fetch', 'overleaf')
        output = subprocess.run(['python3', str(LIB / 'paper_ui.py'), 'status', '--base', 'master'],
                                cwd=self.repo, env=dict(self.env, WORKSPACE_UI='human', NO_COLOR='1'),
                                capture_output=True, text=True)
        self.assertEqual(output.returncode, 0, output.stderr)
        self.assertIn('Branch    master (base)', output.stdout)
        self.assertIn('Changes   ✓ clean', output.stdout)
        self.assertIn('GitHub    ! 1 commit not backed up  → paper backup', output.stdout)
        self.assertIn('Overleaf  ! manuscript differs', output.stdout)
        # Not on a terminal, `paper status` keeps its raw report.
        self.assertIn('Cached synchronization status', self.human('status'))



class HumanCloudTest(test_cloud_lifecycle.CloudLifecycleTest):
    def test_cloud_publish_follows_the_run(self):
        self.paper('start', 'cloud-feature')
        self.commit(self.repo, 'feature.tex', 'feature\n')
        output = self.paper('publish', env=dict(self.env, WORKSPACE_UI='human', NO_COLOR='1'))
        self.assertIn("✓ Back up 'cloud-feature' to GitHub", output)
        self.assertIn('✓ Publish on GitHub Actions', output)
        self.assertIn("✓ Update 'master' from GitHub", output)
        self.assertIn('Published successfully.', output)
        self.assertNotIn('Requested publish', output)


for name in list(vars(test_cloud_lifecycle.CloudLifecycleTest)):
    if name.startswith('test_'):
        setattr(HumanCloudTest, name, None)


if __name__ == '__main__':
    unittest.main()
