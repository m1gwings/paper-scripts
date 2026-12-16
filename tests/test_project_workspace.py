"""Workspace selection, private runtime state, and literal command launch contracts."""
import importlib.util
import contextlib
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / 'lib'))
# The CLI imports its sibling lazily; share the one module object every test patches.
import project_workspace as WORKSPACE  # noqa: E402
spec = importlib.util.spec_from_file_location('workspace_editor_cli', SOURCE / 'lib/workspace_edit.py')
EDITOR = importlib.util.module_from_spec(spec)
spec.loader.exec_module(EDITOR)


class WorkspaceTest(unittest.TestCase):
    def test_editor_edit_validation_accepts_adjacent_unicode_ranges_and_rejects_overlap(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'edits.json'
            first = {'start': {'line': 1, 'column': 1}, 'end': {'line': 1, 'column': 2}, 'text': 'α\nβ'}
            second = {'start': {'line': 1, 'column': 2}, 'end': {'line': 1, 'column': 3}, 'text': ''}
            path.write_text(json.dumps([first, second]))
            self.assertEqual(EDITOR.load_edits(path), [first, second])
            path.write_text(json.dumps([first, first]))
            with self.assertRaisesRegex(ValueError, 'overlapping'):
                EDITOR.load_edits(path)

    def test_old_editor_cannot_receive_live_buffer_mutations(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'edits.json'
            path.write_text(json.dumps([{'start': {'line': 1, 'column': 1},
                'end': {'line': 1, 'column': 1}, 'text': 'new'}]))
            with patch.object(EDITOR, 'live', return_value=[dict(project=str(self.project), session='old', protocol=2)]), \
                    patch.object(EDITOR, 'send') as send:
                with self.assertRaisesRegex(ValueError, 'Reload Editor'):
                    EDITOR.run(['apply', str(self.project / 'file.txt'), '--project', str(self.project),
                        '--expected-version', 'a' * 64, '--edits-file', str(path)])
                send.assert_not_called()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='workspace-control-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.root))
        self.env.start()
        self.addCleanup(self.env.stop)
        # Managed agent tabs export these; tests must not inherit them.
        for name in ('PROJECT_WORKSPACE_ROOT', 'PROJECT_WORKSPACE_ID'):
            os.environ.pop(name, None)
        self.project = self.root / 'paper'
        self.project.mkdir()
        self.record = WORKSPACE.prepare(self.project, 'Friendly project name')
        self.record['tabs'] = [{'id': 5, 'title': 'Paper', 'panes': [{'id': 2, 'title': 'Editor'}]}]

    def test_closed_session_record_can_be_reused_but_live_session_is_preserved(self):
        path=WORKSPACE.runtime_directory()/(self.record['id']+'.json')
        path.write_text(json.dumps(dict(self.record,pid=999999999)))
        with patch.object(WORKSPACE.os,'kill',side_effect=ProcessLookupError):
            WORKSPACE.register(self.record,os.getpid())
        original=path.read_bytes()
        with self.assertRaisesRegex(ValueError,'already running'):
            WORKSPACE.register(self.record,os.getpid())
        self.assertEqual(path.read_bytes(),original)

    def test_editor_reveal_uses_its_existing_terminal_tab_without_desktop_focus(self):
        editor = dict(project=str(self.project), session=self.record['id'], kitty_window='2', protocol=2)
        with patch.dict(sys.modules, {'project_workspace': WORKSPACE, 'desktop_launch': SimpleNamespace(reveal_existing=lambda *args: True)}), \
             patch.object(EDITOR, 'live', return_value=[editor]), \
             patch.object(EDITOR, 'send', return_value={'ok': True}) as send, \
             patch.object(WORKSPACE, 'live_workspaces', return_value=[self.record]), \
             patch.object(WORKSPACE, 'remote', return_value='') as remote, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(EDITOR.run(['view', str(self.project / 'proof.tex'), '--project', str(self.project),
                                         '--line', '42', '--highlight', '--reveal']), 0)
            remote.assert_called_once_with(self.record, 'kitten', '--match', 'id:2',
                                           str(SOURCE / 'lib/kitty_reveal.py'))
            self.assertTrue(send.call_args.kwargs['highlight'])
            self.assertEqual(send.call_args.args[2], 42)

    def test_navigation_requires_updated_editor(self):
        editor = dict(project=str(self.project), session='old', protocol=3)
        with patch.object(EDITOR, 'live', return_value=[editor]), patch.object(EDITOR, 'send') as send:
            with self.assertRaisesRegex(ValueError, 'safe navigation'):
                EDITOR.run([str(self.project/'proof.tex'), '--project', str(self.project), '--navigation'])
            send.assert_not_called()

    def test_source_selection_and_focus_target_the_registered_window(self):
        from unittest.mock import Mock
        editor = dict(project=str(self.project), session=self.record['id'], kitty_window='2', protocol=4)
        desktop = Mock(side_effect=[{'windows':[{'app_id':'workspace-editor', 'title':'Editor — '+self.record['name'], 'id':'42'}]}, {'ok':True}])
        with patch.dict(sys.modules, {'project_workspace':WORKSPACE,'desktop_launch':SimpleNamespace(desktop=desktop)}), \
             patch.object(EDITOR,'live',return_value=[editor]), \
             patch.object(EDITOR,'send',return_value={'ok':True}) as send, \
             patch.object(WORKSPACE,'live_workspaces',return_value=[self.record]), \
             patch.object(WORKSPACE,'remote',return_value=''), contextlib.redirect_stdout(io.StringIO()):
            EDITOR.run([str(self.project/'proof.tex'),'--project',str(self.project),'--line','2','--column','3',
                        '--select-end-line','2','--select-end-column','8','--navigation','--focus'])
            self.assertEqual(send.call_args.kwargs['select_end_column'],8)
            desktop.assert_called_once_with('focus','--app-id','workspace-editor','--title-prefix','Editor — '+self.record['name'])

    def test_old_editor_cannot_silently_ignore_source_link_guards(self):
        editor = dict(project=str(self.project), session=self.record['id'], protocol=1)
        output = io.StringIO()
        with patch.object(EDITOR, 'live', return_value=[editor]), patch.object(EDITOR, 'send') as send, \
             contextlib.redirect_stdout(output):
            self.assertEqual(EDITOR.run([str(self.project / 'proof.tex'), '--project', str(self.project),
                '--if-open', '--if-clean', '--highlight', '--json']), 0)
            send.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())['skipped'], 'editor_needs_restart')

    def test_reveal_changes_only_the_target_tab_manager(self):
        # Kitty 0.49 focus-tab activates the OS window; this helper must never
        # invoke Boss's focus/activation methods, including for an inactive app.
        from unittest.mock import Mock
        handler = SimpleNamespace(result_handler=lambda **kw: lambda f: f)
        spec = importlib.util.spec_from_file_location('kitty_reveal', SOURCE / 'lib/kitty_reveal.py')
        reveal = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'kittens.tui.handler': handler}):
            spec.loader.exec_module(reveal)
        tab = object()
        manager = SimpleNamespace(set_active_tab=Mock())
        pane = SimpleNamespace(os_window_id=7, tabref=lambda: tab)
        boss = SimpleNamespace(window_id_map={2: pane}, os_window_map={7: manager})
        self.assertTrue(reveal.handle_result([], None, 2, boss))
        manager.set_active_tab.assert_called_once_with(tab)
        with self.assertRaisesRegex(ValueError, 'no longer available'):
            reveal.handle_result([], None, 99, boss)

    def test_ui_reload_targets_runtime_without_document_reload(self):
        editor = dict(project=str(self.project), session=self.record['id'], protocol=2)
        with patch.object(EDITOR, 'live', return_value=[editor]), \
             patch.object(EDITOR, 'send', return_value={'ok': True, 'queued': True}) as send, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(EDITOR.run(['reload-ui', '--project', str(self.project), '--json']), 0)
        self.assertIsNone(send.call_args.args[1])
        self.assertEqual(send.call_args.kwargs['action'], 'reload-ui')
        self.assertFalse(send.call_args.kwargs['discard'])

    def test_save_requires_fresh_version_and_advertised_support(self):
        editor = dict(project=str(self.project), session=self.record['id'], protocol=3)
        (self.project / '.git').mkdir()
        file = str(self.project / 'proof.tex')
        with patch.object(EDITOR, 'live', return_value=[editor]), patch.object(EDITOR, 'send') as send:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                EDITOR.run(['save', file])
            with self.assertRaisesRegex(ValueError, 'Reload Editor UI'):
                EDITOR.run(['save', file, '--expected-version', 'a' * 64])
            send.assert_not_called()
            editor['save_controls'] = True
            send.return_value = {'ok': True}
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(EDITOR.run(['save', file, '--expected-version', 'a' * 64]), 0)
            self.assertEqual(send.call_args.kwargs['action'], 'save')
            self.assertEqual(send.call_args.kwargs['expected_version'], 'a' * 64)
            self.assertFalse(send.call_args.kwargs['discard'])

    def test_explicit_session_never_redirects_or_launches_a_replacement(self):
        path = str(self.project / 'proof.tex')
        args = ['save', path, '--project', str(self.project), '--expected-version', 'a' * 64]
        for requested, available in [('editor', 'legacy'), ('gone', 'editor')]:
            other = dict(project=str(self.project), session=available, protocol=3, files=[path],
                         save_controls=True)
            with self.subTest(session=requested), patch.object(EDITOR, 'live', return_value=[other]), \
                    patch.object(EDITOR, 'send', return_value={'ok': True}) as send, \
                    patch.dict(sys.modules, {'project_open': SimpleNamespace(run=self.fail)}), \
                    contextlib.redirect_stdout(io.StringIO()):
                for action in (args, [path, '--project', str(self.project)]):
                    with self.assertRaisesRegex(ValueError, 'session'):
                        EDITOR.run([*action, '--session', requested])
                send.assert_not_called()
                # The inherited workspace is only a hint, unlike an explicit target.
                with patch.dict(os.environ, PROJECT_WORKSPACE_ID=requested):
                    self.assertEqual(EDITOR.run(args), 0)
                self.assertIs(send.call_args.args[0], other)

    def test_explicit_single_editor_beats_a_legacy_file_holder(self):
        path = str(self.project / 'proof.tex')
        single = dict(project=str(self.project), session='editor', protocol=3)
        legacy = dict(single, session='legacy', files=[path])
        with patch.object(EDITOR, 'live', return_value=[legacy, single]), \
                patch.object(EDITOR, 'send', return_value={'ok': True}) as send, \
                contextlib.redirect_stdout(io.StringIO()):
            EDITOR.run(['read', path, '--project', str(self.project), '--session', 'editor'])
            self.assertIs(send.call_args.args[0], single)

    def test_explicit_show_project_rejects_missing_or_incompatible_sessions(self):
        with patch.object(WORKSPACE, 'editor_record', return_value=None), \
                patch.object(EDITOR, 'send') as send:
            for requested in ('editor', 'other'):
                with self.assertRaisesRegex(ValueError, 'session'):
                    EDITOR.run(['show-project', str(self.project), '--session', requested])
            send.assert_not_called()

    def test_micro_must_confirm_the_requested_root_before_shell_switch(self):
        micro = {'session': 'editor', 'endpoint': str(self.root)}
        with patch.object(WORKSPACE, 'editor_record', return_value=self.record), \
                patch.object(EDITOR, 'live', return_value=[micro]), \
                patch.object(EDITOR.secrets, 'token_hex', return_value='request'), \
                patch.object(WORKSPACE, 'activate', return_value={'ok': True}) as activate, \
                contextlib.redirect_stdout(io.StringIO()):
            reply = self.root / 'request.done'
            for value in ('ok', '{"ok": true, "project": "/elsewhere"}'):
                reply.write_text(value)
                with self.assertRaisesRegex(ValueError, 'confirm'):
                    EDITOR.run(['show-project', str(self.project), '--session', 'editor'])
            activate.assert_not_called()
            reply.write_text(json.dumps({'ok': True, 'project': str(self.project.resolve()), 'shown': 'tab'}))
            self.assertEqual(EDITOR.run(['show-project', str(self.project), '--session', 'editor']), 0)
            activate.assert_called_once_with(self.record, self.project.resolve())

    def test_terminal_toggle_retains_processes_and_restores_the_cached_split(self):
        tab = self.record['tabs'][0]
        tab.update(layout='fat', active_window=3, enabled_layouts=['fat:bias=74', 'stack'])
        tab['panes'].append({'id': 3, 'title': 'Shell'})
        with patch.object(WORKSPACE, 'remote') as remote:
            self.assertFalse(WORKSPACE.toggle_terminal(self.record)['terminal_visible'])
            self.assertEqual([c.args[1] for c in remote.call_args_list], ['focus-window', 'goto-layout'])
            self.assertEqual(remote.call_args.args[-1], 'stack')
        tab.update(layout='stack', active_window=2)
        with patch.object(WORKSPACE, 'remote') as remote:
            self.assertTrue(WORKSPACE.toggle_terminal(self.record)['terminal_visible'])
            self.assertEqual(remote.call_args_list[0].args[-1], 'fat:bias=74')
            self.assertEqual(remote.call_args_list[1].args[-1], 'id:3')
        self.assertEqual([p['id'] for p in tab['panes']], [2, 3])

    def test_terminal_toggle_keeps_the_dock_out_of_the_editor_split(self):
        tab = self.record['tabs'][0]
        tab.update(layout='stack', active_window=2, enabled_layouts=['fat:bias=74', 'stack'])
        tab['panes'].append({'id': 7, 'title': 'Editor', 'dock': 'os-window'})
        with patch.object(WORKSPACE, 'remote', return_value='8') as remote:
            self.assertTrue(WORKSPACE.toggle_terminal(self.record)['terminal_visible'])
            self.assertIn('window', remote.call_args_list[0].args)
            self.assertEqual(remote.call_args.args[-1], 'id:8')

    def test_terminal_toggle_refuses_ambiguous_editors(self):
        self.record['tabs'].append(dict(self.record['tabs'][0], id=6))
        with patch.object(WORKSPACE, 'remote') as remote:
            with self.assertRaisesRegex(ValueError, 'unique Editor'):
                WORKSPACE.toggle_terminal(self.record)
            remote.assert_not_called()

    def test_private_runtime_and_live_listing_strip_environment_and_stale_entries(self):
        WORKSPACE.register(self.record, os.getpid())
        self.assertEqual(WORKSPACE.runtime_directory().stat().st_mode & 0o777, 0o700)
        path = WORKSPACE.runtime_directory() / (self.record['id'] + '.json')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        WORKSPACE.register(WORKSPACE.prepare(self.project, 'Stale'), 999999)
        with socket.socket(socket.AF_UNIX) as endpoint:
            endpoint.bind(self.record['socket'])
            response = [{'tabs': [{'id': 5, 'title': 'Paper', 'windows': [
                {'id': 2, 'title': 'Editor', 'env': {'PRIVATE_VALUE': 'do-not-return'}},
                {'id': 7, 'title': 'Shell'}],
                'groups': [{'id': 1, 'windows': [2]},
                           {'id': 2, 'windows': [7], 'dock': {'scope': 'os-window'}}]}]}]
            with patch.object(WORKSPACE, 'remote', return_value=json.dumps(response)):
                records = WORKSPACE.live_workspaces()
            with patch.object(WORKSPACE, 'remote') as remote:
                self.assertEqual(WORKSPACE.live_workspaces(session='absent'), [])
                targeted = WORKSPACE.live_workspaces(session=self.record['id'], inspect_tabs=False)
                self.assertEqual([r['id'] for r in targeted], [self.record['id']])
                remote.assert_not_called()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['tabs'][0]['panes'],
                         [{'id': 2, 'title': 'Editor'}, {'id': 7, 'title': 'Shell', 'dock': 'os-window'}])
        self.assertNotIn('PRIVATE_VALUE', json.dumps(records))
        self.assertNotIn('do-not-return', path.read_text())

    def test_explicit_project_and_ambiguous_window_selection(self):
        self.assertEqual(WORKSPACE.choose([self.record], str(self.project))['id'], self.record['id'])
        second = dict(self.record, id='another')
        with self.assertRaisesRegex(ValueError, 'Multiple workspaces'):
            WORKSPACE.choose([self.record, second], str(self.project))
        self.assertEqual(WORKSPACE.choose([self.record, second], identifier='another')['id'], 'another')
        with self.assertRaisesRegex(ValueError, 'No live managed workspace'):
            WORKSPACE.choose([self.record], str(self.root / 'unrelated'))

    def test_command_arguments_are_literal_and_experiment_cwd_does_not_retarget_window(self):
        experiment = self.root / 'experiment $(touch INJECTED)'
        experiment.mkdir()
        command = ['python3', '-c', 'print("literal `command` and $value")', 'a b', '; touch INJECTED']
        with patch.object(WORKSPACE, 'remote', return_value='42\n') as remote:
            result = WORKSPACE.launch(self.record, title='Experiments', cwd=str(experiment), command=command)
        args = remote.call_args.args
        self.assertEqual(args[0], self.record)
        self.assertIn('--keep-focus', args)
        self.assertIn('id:5', args)
        self.assertEqual(args[args.index('--cwd') + 1], str(experiment))
        self.assertEqual(list(args[-len(command):]), command)
        self.assertIn('"$@"', args[args.index('-ic') + 1])
        self.assertEqual(result['window_id'], 42)
        self.assertFalse((experiment / 'INJECTED').exists())

    def test_split_is_explicit_and_cannot_target_an_unrelated_tab(self):
        with patch.object(WORKSPACE, 'remote', return_value='43') as remote:
            WORKSPACE.launch(self.record, title='SSH', split=True, keep_focus=True)
            args = remote.call_args.args
            self.assertEqual(args[args.index('--type') + 1], 'window')
            self.assertIn('--keep-focus', args)
            self.assertNotIn('--tab-title', args)
        with self.assertRaisesRegex(ValueError, 'does not belong'):
            WORKSPACE.launch(self.record, title='SSH', tab=999)

    def test_cli_dock_uses_the_os_window_scope_and_preserves_focus(self):
        with patch.object(WORKSPACE, 'live_workspaces', return_value=[self.record]), \
                patch.object(WORKSPACE, 'remote', return_value='43') as remote, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(WORKSPACE.run(['run', '--workspace', self.record['id'], '--dock', '--json']), 0)
        args = remote.call_args.args
        self.assertEqual(args[args.index('--type') + 1], 'os-window-dock')
        self.assertIn('--keep-focus', args)
        self.assertNotIn('--tab-title', args)
        self.assertTrue(json.loads(output.getvalue())['dock'])

    def test_runtime_symlink_and_invalid_input_are_rejected(self):
        runtime = WORKSPACE.runtime_directory()
        runtime.rmdir()
        runtime.symlink_to(self.project, target_is_directory=True)
        with self.assertRaises(ValueError):
            WORKSPACE.runtime_directory()
        with self.assertRaises(ValueError):
            WORKSPACE.launch(self.record, title='Wrong\nTitle')
        with self.assertRaisesRegex(ValueError, 'Not a directory'):
            WORKSPACE.launch(self.record, title='Shell', cwd=self.project / 'missing')


if __name__ == '__main__':
    unittest.main()
