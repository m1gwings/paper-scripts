"""Real Git integration tests; neither network nor user credentials are used."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'paper'


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='paper workflow ')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = dict(os.environ, WORKSPACE_UI='plain', GIT_CONFIG_GLOBAL='/dev/null',
                        GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0',
                        GIT_AUTHOR_NAME='Test', GIT_AUTHOR_EMAIL='test@example.invalid',
                        GIT_COMMITTER_NAME='Test', GIT_COMMITTER_EMAIL='test@example.invalid')
        self.repo = self.root / 'local'
        self.git('init', '-q', '-b', 'master', str(self.repo), cwd=self.root)
        self.commit(self.repo, 'main.tex', 'initial\n')
        for remote in ['github', 'overleaf']:
            bare = self.root / remote
            self.git('clone', '-q', '--bare', str(self.repo), str(bare))
            self.git('remote', 'add', remote, str(bare))
        self.git('fetch', '--all')
        self.git('symbolic-ref', 'refs/remotes/overleaf/HEAD', 'refs/remotes/overleaf/master')
        self.other = self.root / 'other'
        self.git('clone', '-q', str(self.root / 'overleaf'), str(self.other))

    def git(self, *args, cwd=None, ok=True):
        r = subprocess.run(['git', *args], cwd=cwd or self.repo,
                           env=self.env, text=True, capture_output=True)
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
        return r.stdout.strip()

    def paper(self, *args, ok=True, env=None, input_text=None):
        r = subprocess.run(['bash', str(SCRIPT), *args], cwd=self.repo,
                           env=env or self.env, text=True, capture_output=True,
                           input=input_text)
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def commit(self, repo, name, text):
        (repo / name).write_text(text)
        self.git('add', name, cwd=repo)
        self.git('commit', '-qm', name, cwd=repo)
        return self.git('rev-parse', 'HEAD', cwd=repo)

    def remote_commit(self, remote, name, text):
        clone = self.root / ('writer-' + remote)
        if clone.exists():
            self.git('pull', '-q', '--ff-only', 'origin', 'master', cwd=clone)
        else:
            self.git('clone', '-q', str(self.root / remote), str(clone))
        oid = self.commit(clone, name, text)
        self.git('push', '-q', 'origin', 'master', cwd=clone)
        return oid

    def test_start_includes_both_remotes_without_publishing(self):
        gh = self.remote_commit('github', 'cloud.tex', 'cloud\n')
        ol = self.remote_commit('overleaf', 'collaborator.tex', 'collaborator\n')
        self.paper('start', 'experiment')
        self.assertEqual(self.git('branch', '--show-current'), 'experiment')
        self.assertTrue((self.repo / 'cloud.tex').exists())
        self.assertTrue((self.repo / 'collaborator.tex').exists())
        self.assertEqual(self.git('rev-parse', 'master', cwd=self.root / 'github'), gh)
        self.assertEqual(self.git('rev-parse', 'master', cwd=self.root / 'overleaf'), ol)

    def test_publish_reconciles_and_keeps_feature(self):
        self.paper('start', 'experiment')
        self.commit(self.repo, 'feature.tex', 'feature\n')
        feature_backup = self.git('rev-parse', 'HEAD')
        self.paper('backup')
        self.remote_commit('github', 'cloud.tex', 'cloud\n')
        self.remote_commit('overleaf', 'coauthor.tex', 'coauthor\n')
        self.paper('publish')
        self.assertEqual(self.git('branch', '--show-current'), 'master')
        final = self.git('rev-parse', 'master')
        for remote in ['github', 'overleaf']:
            self.assertEqual(self.git('rev-parse', 'master^{tree}', cwd=self.root / remote),
                             self.git('rev-parse', 'master^{tree}'))
        self.assertEqual(self.git('rev-parse', 'experiment'), final)
        for branch in ('experiment', 'master'):
            self.assertEqual(self.git('rev-parse', '--symbolic-full-name', branch + '@{upstream}'),
                             'refs/remotes/github/' + branch)
        self.git('merge-base', '--is-ancestor', feature_backup, final)
        self.assertEqual(self.git('rev-list', '--merges', 'master',
                                  cwd=self.root / 'overleaf'), '')
        for file in ['feature.tex', 'cloud.tex', 'coauthor.tex']:
            self.assertTrue((self.repo / file).exists())

    def test_dirty_and_conflicting_start_never_creates_feature(self):
        (self.repo / 'dirty').write_text('dirty')
        self.paper('start', 'experiment', ok=False)
        (self.repo / 'dirty').unlink()
        self.commit(self.repo, 'main.tex', 'local\n')
        self.remote_commit('overleaf', 'main.tex', 'remote\n')
        self.paper('start', 'experiment', ok=False)
        self.git('show-ref', '--verify', 'refs/heads/experiment', ok=False)
        self.assertTrue((self.repo / '.git' / 'MERGE_HEAD').exists())

    def test_sync_requires_base_and_fetches_cloud_work(self):
        self.remote_commit('github', 'cloud.tex', 'cloud\n')
        self.paper('sync')
        self.assertTrue((self.repo / 'cloud.tex').exists())
        self.paper('start', 'experiment')
        self.paper('sync', ok=False)

    def test_backup_cannot_overwrite_fresh_remote_work(self):
        remote_oid = self.remote_commit('github', 'cloud.tex', 'cloud\n')
        self.commit(self.repo, 'local.tex', 'local\n')
        self.git('fetch', 'github')
        self.paper('backup', ok=False)
        self.assertEqual(self.git('rev-parse', 'master', cwd=self.root / 'github'), remote_oid)

    def test_invalid_existing_and_unreachable_start(self):
        for name in ['master', 'bad name', '--force']:
            self.paper('start', name, ok=False)
        self.git('remote', 'set-url', 'github', str(self.root / 'missing'))
        self.paper('start', 'experiment', ok=False)
        self.assertEqual(self.git('branch', '--show-current'), 'master')

    def test_nonstandard_base(self):
        for repo in [self.repo, self.root / 'github', self.root / 'overleaf']:
            self.git('branch', '-m', 'master', 'collaboration', cwd=repo)
        self.git('fetch', '--all', '--prune')
        self.git('symbolic-ref', 'refs/remotes/overleaf/HEAD', 'refs/remotes/overleaf/collaboration')
        self.paper('start', 'experiment')
        self.commit(self.repo, 'feature.tex', 'feature\n')
        self.paper('publish')
        self.assertEqual(self.git('branch', '--show-current'), 'collaboration')

    def test_publish_equal_content_with_recreated_history_is_idempotent(self):
        self.commit(self.repo, 'main.tex', 'intermediate\n')
        github_tip = self.commit(self.repo, 'main.tex', 'accepted final\n')
        self.git('push', 'github', 'master')
        overleaf_tip = self.commit(self.other, 'main.tex', 'accepted final\n')
        self.git('push', 'origin', 'master', cwd=self.other)
        for remote in ['github', 'overleaf']:
            self.git('config', 'receive.denyNonFastforwards', 'true',
                     cwd=self.root / remote)
        self.git('fetch', 'overleaf')
        status = self.paper('status')
        self.assertIn('overleaf/master      Manuscript synchronized', status)
        self.assertNotIn('local-only 2, remote-only 1', status)
        self.assertIn('committed files: aligned; history: local-only 2, remote-only 1',
                      self.paper('status', '--verbose'))
        self.paper('publish')
        self.assertEqual(self.git('rev-parse', 'HEAD'), github_tip)
        self.assertEqual(self.git('rev-parse', 'master', cwd=self.root / 'overleaf'),
                         overleaf_tip)
        self.assertFalse((self.repo / '.git' / 'rebase-merge').exists())
        self.paper('start', 'next-edit')
        self.commit(self.repo, 'new.tex', 'new work\n')
        self.commit(self.repo, 'main.tex', 'updated accepted final\n')
        self.paper('publish')
        for remote, old in [('github', github_tip), ('overleaf', overleaf_tip)]:
            tip = self.git('rev-parse', 'master', cwd=self.root / remote)
            self.git('merge-base', '--is-ancestor', old, tip)
            self.assertEqual(self.git('rev-parse', 'master^{tree}',
                                      cwd=self.root / remote),
                             self.git('rev-parse', 'HEAD^{tree}'))
        published = self.git('rev-parse', 'master', cwd=self.root / 'overleaf')
        self.assertEqual(self.git('rev-list', '--merges', 'master',
                                  cwd=self.root / 'overleaf'), '')
        self.paper('publish')
        self.assertEqual(self.git('rev-parse', 'master', cwd=self.root / 'overleaf'),
                         published)
        self.remote_commit('overleaf', 'coauthor.tex', 'keep remote work\n')
        self.commit(self.repo, 'main.tex', 'next local revision\n')
        # Simulate a fresh clone: recover the content base from the export trailer.
        self.git('update-ref', '-d', 'refs/paper-sync/master/source')
        self.git('update-ref', '-d', 'refs/paper-sync/master/overleaf')
        self.paper('publish')
        self.assertEqual((self.repo / 'coauthor.tex').read_text(), 'keep remote work\n')
        self.assertEqual((self.repo / 'main.tex').read_text(), 'next local revision\n')
        self.assertEqual(self.git('rev-parse', 'master^{tree}', cwd=self.root / 'overleaf'),
                         self.git('rev-parse', 'HEAD^{tree}'))

    def test_status_labels_content_differences_and_uncommitted_work(self):
        (self.repo / 'main.tex').write_text('unsaved to git\n')
        status = self.paper('status')
        self.assertIn(' M main.tex', status)
        self.assertEqual(status.count('committed files: aligned; history: aligned'), 1)
        self.assertIn('overleaf/master      Manuscript synchronized', status)
        self.git('add', 'main.tex')
        self.git('commit', '-qm', 'Local committed edit')
        status = self.paper('status')
        self.assertEqual(status.count('committed files: differ; history: local-only 1, remote-only 0'), 1)
        self.assertIn('overleaf/master      Manuscript differs', status)

    def test_clear_feature_branches_replaces_clear_experiments(self):
        self.paper('start', 'published-feature')
        self.git('switch', 'master')
        self.git('branch', 'local-feature')
        self.git('push', '-q', 'github', 'master:refs/heads/remote-feature')

        self.paper('clear-experiments', ok=False)
        plan = self.paper('clear-feature-branches')
        self.assertIn('No branches deleted.', plan)
        self.assertIn('local-feature', self.git('branch', '--list'))
        output = self.paper('clear-feature-branches', '--all-merged',
                            input_text='DELETE MERGED BRANCHES\n')

        self.assertIn('Selected merged branches removed.', output)
        self.assertEqual(self.git('for-each-ref', '--format=%(refname:short)',
                                  'refs/heads/'), 'master')
        self.assertEqual(self.git('for-each-ref', '--format=%(refname:short)',
                                  'refs/heads/', cwd=self.root / 'github'), 'master')

    def test_cleanup_retains_unmerged_local_and_remote_tips(self):
        self.git('switch', '-c', 'unmerged')
        self.commit(self.repo, 'keep.tex', 'unfinished\n')
        self.git('push', '-q', 'github', 'unmerged')
        self.git('switch', 'master')
        output = self.paper('clear-feature-branches', 'unmerged', '--yes', ok=False)
        self.assertIn('not merged into both', output)
        self.git('show-ref', '--verify', 'refs/heads/unmerged')
        self.git('show-ref', '--verify', 'refs/heads/unmerged', cwd=self.root / 'github')

    def test_cleanup_refuses_remote_work_hidden_by_merged_local_name(self):
        self.git('branch', 'split')
        self.git('switch', '-c', 'writer')
        self.commit(self.repo, 'remote.tex', 'remote work\n')
        self.git('push', '-q', 'github', 'writer:refs/heads/split')
        self.git('switch', 'master')
        self.paper('clear-feature-branches', 'split', '--yes', ok=False)
        self.git('show-ref', '--verify', 'refs/heads/split', cwd=self.root / 'github')

    def test_cleanup_refuses_branch_in_another_worktree_and_base(self):
        self.git('branch', 'occupied')
        self.git('worktree', 'add', '-q', str(self.root / 'worktree'), 'occupied')
        self.paper('clear-feature-branches', 'occupied', '--yes', ok=False)
        self.paper('clear-feature-branches', 'master', '--yes', ok=False)
        self.git('show-ref', '--verify', 'refs/heads/occupied')

    def test_cleanup_dry_run_and_cancel_do_not_delete(self):
        self.git('branch', 'done')
        self.git('push', '-q', 'github', 'done')
        self.paper('clear-feature-branches', 'done', '--yes', '--dry-run')
        self.paper('clear-feature-branches', 'done', input_text='no\n')
        self.git('show-ref', '--verify', 'refs/heads/done')
        self.git('show-ref', '--verify', 'refs/heads/done', cwd=self.root / 'github')

    def test_cleanup_requires_integration_on_github_too(self):
        self.git('switch', '-c', 'local-only')
        self.commit(self.repo, 'only.tex', 'not backed up\n')
        self.git('switch', 'master')
        self.git('merge', '--ff-only', 'local-only')
        self.paper('clear-feature-branches', 'local-only', '--yes', ok=False)
        self.git('show-ref', '--verify', 'refs/heads/local-only')


if __name__ == '__main__':
    unittest.main()

class LeaseTest(WorkflowTest):
    def race_overleaf(self, *, human=False, feature=False, fetch=True, change=True):
        if feature:
            self.paper('start', 'my-work')
        if change:
            self.commit(self.repo, 'local.tex', 'local\n')
        competing = self.commit(self.other, 'concurrent.tex', 'keep this work\n')
        hook = self.repo / '.git/hooks/pre-push'
        hook.write_text(
            '#!/bin/sh\nset -e\n[ "$1" = github ] || exit 0\n'
            '(unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_PREFIX\n'
            f'git -C {shlex.quote(str(self.other))} push origin master)\n'
            + ('git fetch overleaf\n' if fetch else ''))
        hook.chmod(0o755)
        env = dict(self.env, WORKSPACE_UI='human' if human else 'plain')
        self.paper('publish', ok=False, env=env)
        self.assertEqual(self.git('rev-parse', 'master', cwd=self.root / 'overleaf'), competing)
        hook.unlink()
        self.paper('publish', env=env)
        files = self.git('ls-tree', '--name-only', 'master', cwd=self.root / 'overleaf').splitlines()
        self.assertIn('concurrent.tex', files)
        if change:
            self.assertIn('local.tex', files)

    def test_overleaf_background_fetch_during_base_backup(self):
        self.race_overleaf()

    def test_overleaf_background_fetch_during_human_feature_backup(self):
        self.race_overleaf(human=True, feature=True)

    def test_overleaf_update_without_fetch_rejects_non_fast_forward(self):
        self.race_overleaf(fetch=False)

    def test_overleaf_update_with_unchanged_projection_and_no_fetch(self):
        self.race_overleaf(change=False, fetch=False)

    def test_local_branch_advancing_during_backup_stops_export(self):
        previous = self.git('rev-parse', 'master', cwd=self.root / 'overleaf')
        backed_up = self.commit(self.repo, 'local.tex', 'local\n')
        hook = self.repo / '.git/hooks/pre-push'
        hook.write_text('#!/bin/sh\nset -e\n[ "$1" = github ] || exit 0\n'
                        'echo later >unreviewed.tex\ngit add unreviewed.tex\ngit commit -qm later\n')
        hook.chmod(0o755)
        self.paper('publish', ok=False)
        self.assertEqual(self.git('rev-parse', 'master', cwd=self.root / 'github'), backed_up)
        self.assertEqual(self.git('rev-parse', 'master', cwd=self.root / 'overleaf'), previous)

    def test_export_records_the_backup_even_if_local_branch_advances_during_push(self):
        backed_up = self.commit(self.repo, 'local.tex', 'local\n')
        hook = self.repo / '.git/hooks/pre-push'
        hook.write_text('#!/bin/sh\nset -e\n[ "$1" = overleaf ] || exit 0\n'
                        'echo later >later.tex\ngit add later.tex\ngit commit -qm later\n')
        hook.chmod(0o755)
        self.paper('publish')
        self.assertNotEqual(self.git('rev-parse', 'master'), backed_up)
        for remote in ('github', 'overleaf'):
            self.assertEqual(self.git('rev-parse', 'master', cwd=self.root / remote), backed_up)
        for ref in ('source', 'overleaf'):
            self.assertEqual(self.git('rev-parse', f'refs/paper-sync/master/{ref}'), backed_up)

    def test_background_fetch_cannot_refresh_publication_lease(self):
        # The hook models a concurrent writer and an editor auto-fetch occurring
        # after our synchronization snapshot but before publication.
        writer = self.root / 'concurrent-writer'
        self.git('clone', '-q', str(self.root / 'github'), str(writer))
        competing = self.commit(writer, 'concurrent.tex', 'keep this work\n')
        self.git('push', 'origin', 'HEAD:refs/heads/concurrent', cwd=writer)
        self.commit(self.repo, 'local.tex', 'local\n')
        self.remote_commit('overleaf', 'coauthor.tex', 'coauthor\n')
        hook = self.repo / '.git/hooks/post-merge'
        hook.write_text('#!/bin/sh\n' +
                        'git --git-dir=' + shlex.quote(str(self.root / 'github')) +
                        ' update-ref refs/heads/master ' + competing + '\n' +
                        'git fetch github\n')
        hook.chmod(0o755)
        self.paper('publish', ok=False)
        self.assertEqual(self.git('rev-parse', 'master', cwd=self.root / 'github'), competing)
        self.assertNotEqual(self.git('rev-parse', 'master', cwd=self.root / 'overleaf'),
                            self.git('rev-parse', 'master'))

for name in list(WorkflowTest.__dict__):
    if name.startswith('test_'):
        setattr(LeaseTest, name, None)
