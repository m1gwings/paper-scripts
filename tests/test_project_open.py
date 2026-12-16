"""Exercise the public launchers without opening desktop applications."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import fcntl
import shlex
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
import project_open


SOURCE = Path(__file__).resolve().parents[1]


class ProjectOpenTest(unittest.TestCase):
    def test_ready_control_socket_ends_startup_wait_immediately(self):
        process = mock.Mock()
        process.communicate.side_effect = subprocess.TimeoutExpired('kitty', project_open.SESSION_POLL_INTERVAL)
        with mock.patch.object(project_open.Path, 'is_socket', return_value=True):
            project_open.start_session(process, 'session contents', '/unused/socket')
        process.communicate.assert_called_once_with('session contents', timeout=project_open.SESSION_POLL_INTERVAL)

    def test_startup_failure_before_control_socket_is_observed(self):
        process = mock.Mock()
        process.communicate.side_effect = [subprocess.TimeoutExpired('kitty', project_open.SESSION_POLL_INTERVAL), None]
        with mock.patch.object(project_open.Path, 'is_socket', return_value=False):
            project_open.start_session(process, 'session contents', '/unused/socket')
        self.assertEqual(process.communicate.call_count, 2)
        self.assertEqual(process.communicate.call_args.kwargs, {'timeout': project_open.SESSION_POLL_INTERVAL})

    def test_slow_startup_retains_bounded_failure_detection(self):
        process = mock.Mock()
        process.communicate.side_effect = subprocess.TimeoutExpired('kitty', project_open.SESSION_POLL_INTERVAL)
        with mock.patch.object(project_open.Path, 'is_socket', return_value=False), \
                mock.patch.object(project_open.time, 'monotonic', side_effect=[0, .5, 1]):
            project_open.start_session(process, 'session contents', '/unused/socket')
        self.assertEqual(process.communicate.call_count, 2)

    def test_personal_hook_runs_once_and_can_be_skipped(self):
        config = self.root / 'config'
        (config / 'project-open').mkdir(parents=True)
        self.env['XDG_CONFIG_HOME'] = str(config)
        hook = self.root / 'hook.py'
        hook.write_text('import json,sys\nfrom pathlib import Path\n'
                        f'p=Path({str(self.root / "hook.json")!r})\n'
                        'p.write_text(json.dumps(sys.argv[1:]))\n')
        (config / 'project-open/config.json').write_text(json.dumps(
            {'post_open': [sys.executable, str(hook)]}))
        result = subprocess.run([str(SOURCE / 'project-open'), str(self.project)],
                                env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        args = json.loads((self.root / 'hook.json').read_text())
        self.assertEqual(args.count('--session'), 1)
        self.assertIn(str(self.project), args)
        self.assertIn('--no-reader', args)
        self.assertNotIn('--editor-window', args)
        self.assertNotIn('--phase', args)
        (self.root / 'hook.json').unlink()
        result = subprocess.run([str(SOURCE / 'project-open'), '--no-post-open', str(self.project)],
                                env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / 'hook.json').exists())

    def test_absent_hook_allows_independent_startup(self):
        with mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.root / 'absent-config')}):
            self.assertTrue(project_open.phased_open())

    def test_phased_open_reveals_editor_while_reader_is_still_starting(self):
        events = self.desktop_fixture()
        config = self.root / 'config'
        (config / 'project-open').mkdir(parents=True)
        self.env['XDG_CONFIG_HOME'] = str(config)
        hook = self.root / 'phase_hook.py'
        hook.write_text('import json,sys\nfrom pathlib import Path\n'
                        f'events=Path({str(events)!r})\n'
                        'with events.open("a") as f: f.write(json.dumps(sys.argv[1:])+"\\n")\n')
        (config / 'project-open/config.json').write_text(json.dumps(
            dict(post_open=[sys.executable, str(hook)], phased_open=True)))
        reader = self.bin / 'workspace-read'
        reader.write_text(f'#!{sys.executable}\n' +
            'import json,time\nfrom pathlib import Path\n' +
            f'events=Path({str(events)!r})\n' +
            'deadline=time.monotonic()+3\n' +
            'while time.monotonic()<deadline:\n'
            ' calls=[json.loads(line) for line in events.read_text().splitlines()]\n'
            ' if ["reveal","--window","editor"] in calls: break\n'
            ' time.sleep(.01)\n'
            'else: raise SystemExit("Editor waited for Reader")\n'
            'print(json.dumps(dict(ok=True, windowTitle="Reader — Launch Fixture")))\n')
        self.launch('--terminal')
        calls = [json.loads(line) for line in events.read_text().splitlines()]
        phases = [c[c.index('--phase') + 1] for c in calls if '--phase' in c]
        self.assertEqual(phases, ['editor', 'reader'])
        editor_phase = next(c for c in calls if '--phase' in c and 'editor' in c)
        self.assertEqual(editor_phase[editor_phase.index('--editor-window') + 1], 'editor')

    def test_failed_personal_hook_keeps_successful_open(self):
        config = self.root / 'config'
        (config / 'project-open').mkdir(parents=True)
        self.env['XDG_CONFIG_HOME'] = str(config)
        (config / 'project-open/config.json').write_text(json.dumps(
            {'post_open': [sys.executable, '-c', 'import sys; sys.exit(7)']}))
        result = subprocess.run([str(SOURCE / 'project-open'), str(self.project)],
                                env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('placement hook incomplete', result.stderr)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(
            prefix='pe ', dir='/private/tmp' if Path('/private/tmp').is_dir() else None, ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.stop_watcher)
        self.root = Path(self.tmp.name)
        self.project = self.root / 'project $(touch INJECTED)'
        self.project.mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.log = self.root / 'launch.json'
        self.env = dict(os.environ, HOME=str(self.root),
                        XDG_STATE_HOME=str(self.root / 'state'),
                        XDG_RUNTIME_DIR=str(self.root / 'runtime'),
                        PATH=str(self.bin) + os.pathsep + os.defpath,
                        GIT_CONFIG_GLOBAL=str(self.root / 'gitconfig'),
                        GIT_CONFIG_NOSYSTEM='1', LAUNCH_LOG=str(self.log),
                        NO_COLOR='1', CODEX_CI='1')
        self.env.pop('PAPER_EDITOR', None)
        for command in ('kitty', 'code', 'micro'):
            stub = self.bin / command
            stub.write_text(f'#!{sys.executable}\n' + '''import json, os, sys
from pathlib import Path
Path(os.environ['LAUNCH_LOG']).write_text(json.dumps({
    'program': Path(sys.argv[0]).name, 'args': sys.argv[1:], 'cwd': os.getcwd(),
    'session': sys.stdin.read() if Path(sys.argv[0]).name == 'kitty' else '',
    'NO_COLOR': os.environ.get('NO_COLOR'), 'CODEX_CI': os.environ.get('CODEX_CI'),
    'project_name': os.environ.get('PROJECT_WORKSPACE_NAME')
}))
''')
            stub.chmod(0o755)
        self.git('init', '-q', str(self.project))

    def watcher(self, *args):
        return subprocess.run([sys.executable, str(SOURCE / 'lib/build_watcher.py'), *args], env=self.env,
                              text=True, capture_output=True, check=True, timeout=30).stdout

    def watcher_log(self):
        log = self.root / 'state/paper/watch.log'
        return log.read_text() if log.exists() else ''

    def wait_watcher_log(self, text, count=1):
        """Editors register in the background; wait for the watcher to log it."""
        import time
        deadline = time.monotonic() + 15
        while self.watcher_log().count(text) < count:
            self.assertLess(time.monotonic(), deadline, self.watcher_log())
            time.sleep(.05)
        return self.watcher_log()

    def stop_watcher(self):
        socket = self.root / 'runtime/paper/watch.sock'
        if not socket.exists():
            return
        self.watcher('stop')
        import time
        deadline = time.monotonic() + 5
        while socket.exists() and time.monotonic() < deadline:
            time.sleep(.05)

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.project, env=self.env,
                              text=True, capture_output=True, check=True).stdout

    def launch(self, *args, cwd=None, generic=False, env=None, script=None, ok=True):
        program = script or SOURCE / ('project-open' if generic else 'paper')
        command = ['bash', str(program), *([] if generic else ['open']), *args]
        result = subprocess.run(command, cwd=cwd or self.project, env=env or self.env,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def record(self):
        return json.loads(self.log.read_text())

    def test_default_vscode_opens_repository_root_without_remotes(self):
        nested = self.project / 'notes'
        nested.mkdir()
        before = self.git('status', '--porcelain')
        self.launch(cwd=nested)
        self.assertEqual(self.record()['program'], 'code')
        self.assertEqual(self.record()['args'], ['--new-window', str(self.project)])
        self.assertEqual(self.git('status', '--porcelain'), before)
        self.assertFalse((self.project / 'INJECTED').exists())

    def test_configuration_environment_and_explicit_flag_precedence(self):
        self.git('config', '--global', 'paper.editor', 'terminal')
        self.launch()
        self.assertEqual(self.record()['program'], 'kitty')
        self.git('config', 'paper.editor', 'vscode')
        self.launch()
        self.assertEqual(self.record()['program'], 'code')
        env = dict(self.env, PAPER_EDITOR='terminal')
        self.launch(env=env)
        self.assertEqual(self.record()['program'], 'kitty')
        self.launch('--vscode', env=env)
        self.assertEqual(self.record()['program'], 'code')
        self.launch('--terminal')
        self.assertEqual(self.record()['program'], 'kitty')

    def test_generic_directory_and_workspace_contract(self):
        self.launch(str(self.project), generic=True, cwd=self.root)
        data = self.record()
        if sys.platform != 'darwin':
            self.assertIn('--start-as', data['args'])
            self.assertEqual(data['args'][data['args'].index('--start-as') + 1], 'minimized')
        self.assertEqual(data['program'], 'kitty')
        self.assertEqual(data['cwd'], str(self.project))
        self.assertEqual(data['args'][data['args'].index('--directory') + 1], str(self.project))
        self.assertEqual(data['args'][data['args'].index('--session') + 1], '-')
        self.assertIn('launch --title Editor --var workspace_role=editor', data['session'])
        self.assertIn('layout fat:bias=74', data['session'])
        self.assertIn('launch --title Shell', data['session'])
        self.assertIn(shlex.quote(f'workspace_project={self.project}'), data['session'])
        self.assertIn('tab_bar_filter=not var:workspace_parked', data['args'])
        self.assertTrue(data['args'][data['args'].index('--listen-on') + 1].endswith('/editor.sock'))
        self.assertIn('allow_remote_control=socket-only', data['args'])
        for event in ('press', 'click', 'doublepress', 'triplepress'):
            self.assertIn(f'mouse_map shift+left {event} grabbed', data['args'])
        self.assertIn('--listen-on', data['args'])
        records = list((self.root / 'runtime/project-workspaces').glob('*.json'))
        self.assertEqual([r.name for r in records], ['editor.json'])
        self.assertTrue(json.loads(records[0].read_text())['single'])
        self.assertIsNone(data['NO_COLOR'])
        self.assertIsNone(data['CODEX_CI'])
        self.launch('--vscode', str(self.root), generic=True)
        self.assertEqual(self.record()['args'], ['--new-window', str(self.root)])

    def test_invalid_options_and_defaults_do_not_launch(self):
        for args in [('--terminal', '--vscode'), ('--unknown',), ('unexpected-path',)]:
            self.launch(*args, ok=False)
        self.git('config', 'paper.editor', 'misspelled')
        self.assertIn('terminal or vscode', self.launch(ok=False))
        self.assertFalse(self.log.exists())
        self.launch('--vscode')
        self.assertEqual(self.record()['program'], 'code')

    def test_help_outside_repository_and_missing_dependency(self):
        self.assertIn('paper.editor', self.launch('--help', cwd=self.root))
        self.launch(cwd=self.root, ok=False)
        self.launch(str(self.root / 'missing'), generic=True, ok=False)
        (self.bin / 'micro').unlink()
        self.assertIn("'micro' is not installed", self.launch('--terminal', ok=False))
        self.assertFalse(self.log.exists())

    def test_initialized_consumer_has_self_contained_open_command(self):
        subprocess.run(['bash', str(SOURCE / 'paper'), 'init'], cwd=self.project,
                       env=self.env, capture_output=True, text=True, check=True)
        runtime = self.project / '.paper/runtime'
        self.assertTrue((runtime / 'lib/project_open.py').is_file())
        self.assertTrue((runtime / 'lib/build.py').is_file())
        self.assertTrue((runtime / 'lib/project_workspace.py').is_file())
        self.launch('--terminal', script=runtime / 'paper')
        self.assertEqual(self.record()['program'], 'kitty')
        self.assertIn('new_tab Build', self.record()['session'])
        self.assertIn('output/.latex/.watch.log', self.record()['session'])
        # The shared watcher runs the vendored runtime and registers the single Editor.
        log = self.wait_watcher_log(f'Registered {self.project} client editor ')
        self.assertIn(f'serving from {runtime / "lib"}', log)

    def test_terminal_startup_failure_is_reported(self):
        (self.bin / 'kitty').write_text('#!/bin/sh\necho "Unsupported layout" >&2\nexit 3\n')
        output = self.launch('--terminal', ok=False)
        self.assertIn('Unsupported layout', output)
        self.assertIn('Kitty startup log:', output)

    def test_project_metadata_controls_title_prompt_and_watch_source(self):
        (self.project / '.paper').mkdir()
        (self.project / '.paper/config.json').write_text(json.dumps({
            'project_name': 'CMABs with Ranking Feedback',
            'document_type': 'poster', 'root_tex': 'poster.tex'}))
        (self.project / 'poster.tex').write_text('Poster source.\n')
        self.launch('--terminal')
        record = self.record()
        self.assertEqual(record['project_name'], 'CMABs with Ranking Feedback')
        self.assertEqual(record['args'][record['args'].index('--title') + 1], 'Editor')
        self.assertIn('new_tab Editor', record['session'])
        self.assertIn('micro +1:1 ' + shlex.quote(str(self.project / 'poster.tex')), record['session'])
        self.assertIn('new_tab Build', record['session'])
        self.launch('--terminal', '--new')  # A separate per-project window keeps its component label.
        record = self.record()
        self.assertIn('Editor — CMABs with Ranking Feedback · Poster', record['args'])
        self.assertIn('new_tab Poster', record['session'])
        self.assertIn('micro +1:1 ' + shlex.quote(str(self.project / 'poster.tex')), record['session'])
        self.assertNotIn('build --watch', record['session'])
        self.assertIn('new_tab Build', record['session'])  # follows the shared watcher's log
        self.wait_watcher_log(f'Registered {self.project} client editor:')
        self.assertFalse((self.project / 'INJECTED').exists())

    def test_project_name_survives_reinitialization(self):
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        for _ in range(2):
            subprocess.run(['bash', str(SOURCE / 'paper'), 'init'], cwd=self.project,
                           env=self.env, capture_output=True, text=True, check=True)
            path = self.project / '.paper/config.json'
            config = json.loads(path.read_text())
            self.assertTrue(config['project_name'])
            config['project_name'] = 'My informal project name'
            path.write_text(json.dumps(config))
        self.assertEqual(json.loads(path.read_text())['project_name'], 'My informal project name')

    def test_native_reader_receives_session_output_without_desktop_placement(self):
        viewer_log, layout_log = self.root / 'reader.json', self.root / 'layout.json'
        for name, log, response in [('workspace-read', viewer_log, {'ok': True, 'windowTitle': 'Preview · Reader'}),
                                    ('workspace-layout', layout_log, {'monitor_assignments_verified': True})]:
            stub = self.bin / name
            stub.write_text(f'#!{sys.executable}\nimport json,sys\nfrom pathlib import Path\n'
                            f'Path({str(log)!r}).write_text(json.dumps(sys.argv[1:]))\n'
                            f'print({json.dumps(response)!r})\n')
            stub.chmod(0o755)
        (self.project / 'main.tex').write_text('A source fixture.\n')
        self.launch('--terminal')
        viewer = json.loads(viewer_log.read_text())
        self.assertNotIn('--background', viewer)
        self.assertNotIn('--focus', viewer)
        self.assertEqual(viewer[-1], str(self.project / 'output/main.pdf'))
        self.assertEqual(viewer[viewer.index('--project') + 1], str(self.project))
        records = list((self.root / 'runtime/project-workspaces').glob('*.json'))
        self.assertEqual(viewer[viewer.index('--session') + 1], json.loads(records[0].read_text())['id'])
        self.assertFalse(layout_log.exists())
        self.assertFalse((self.project / 'INJECTED').exists())

        # Reusing an editor must select/reveal the manuscript too, with neither
        # a second editor nor another build watcher.
        session = viewer[viewer.index('--session') + 1]
        endpoint = self.root / f'runtime/workspace-editors/{os.getpid()}-fixture'
        endpoint.mkdir(parents=True)
        (endpoint / 'record.json').write_text(json.dumps({'pid': os.getpid(), 'project': str(self.project),
            'session': session, 'endpoint': str(endpoint), 'protocol': 1}))
        self.log.unlink()
        viewer_log.unlink()
        (self.project / 'output/.latex').mkdir(parents=True)
        with (self.project / 'output/.main.watch.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn('Reused editor', self.launch('--terminal', '--session', session))
        self.assertFalse(self.log.exists())
        self.assertEqual(json.loads(viewer_log.read_text()), viewer)
        self.assertFalse(layout_log.exists())

    def desktop_fixture(self, reused=False):
        # Reused fixtures are per-project Editors of earlier releases.
        title = 'Editor — Launch Fixture · Paper' if reused else 'Editor'
        (self.project / '.paper').mkdir(exist_ok=True)
        (self.project / '.paper/config.json').write_text(json.dumps({
            'project_name': 'Launch Fixture', 'document_type': 'paper'}))
        (self.project / 'main.tex').write_text('Source fixture.\n')
        events = self.root / 'events.jsonl'
        for program in ('workspace-desktop', 'workspace-read'):
            stub = self.bin / program
            stub.write_text(f'#!{sys.executable}\nimport json,sys\nfrom pathlib import Path\n'
                            f'events=Path({str(events)!r})\n'
                            'with events.open("a") as f: f.write(json.dumps(sys.argv[1:])+"\\n")\n'
                            f'windows=([{{"id":"editor","app_id":"workspace-editor","title":{title!r}}}] '
                            f'if {reused!r} or Path({str(self.log)!r}).exists() else [])\n'
                            'print(json.dumps({"ok":True,"capabilities":[4],"windows":windows}))\n')
            stub.chmod(0o755)
        self.env['XDG_CURRENT_DESKTOP'] = 'COSMIC'
        return events

    def test_reading_library_keeps_new_editor_minimized_and_focuses_reader(self):
        events = self.desktop_fixture()
        note = self.project / 'research_index.md'
        note.write_text('# Research index\n')
        self.launch('--read', note.name, '--focus', str(self.project), generic=True)
        calls = [json.loads(line) for line in events.read_text().splitlines()]
        self.assertFalse(any(c[0] in ('reveal', 'focus') for c in calls))
        reader = next(c for c in calls if '--project' in c)
        self.assertIn('--focus', reader)
        self.assertEqual(reader[-1], str(note))
        self.assertIn('--session', reader)
        self.assertIn(str(note), self.record()['session'])

    def test_reading_reuses_editor_without_touching_unsaved_buffers(self):
        events = self.desktop_fixture(reused=True)
        note = self.project / 'research_index.md'
        note.write_text('# Research index\n')
        endpoint = self.root / f'runtime/workspace-editors/{os.getpid()}-fixture'
        endpoint.mkdir(parents=True)
        (endpoint / 'record.json').write_text(json.dumps({'pid': os.getpid(),
            'project': str(self.project), 'session': 'paired', 'endpoint': str(endpoint), 'protocol': 1}))
        self.assertIn('Reused editor', self.launch('--read', note.name, '--session', 'paired', str(self.project), generic=True))
        calls = [json.loads(line) for line in events.read_text().splitlines()]
        self.assertIn(['minimize', '--window', 'editor'], calls)
        self.assertFalse(any(c[0] in ('reveal', 'focus') for c in calls))
        reader = next(c for c in calls if '--project' in c)
        self.assertEqual(reader[reader.index('--session') + 1], 'paired')
        self.assertFalse(self.log.exists())
        self.assertFalse((endpoint / 'request.json').exists())

    def test_invalid_library_entry_does_not_launch_editor(self):
        self.launch('--read', '../missing.md', str(self.project), generic=True, ok=False)
        self.assertFalse(self.log.exists())

    def test_desktop_focus_is_last_after_reader_startup(self):
        events = self.desktop_fixture()
        self.launch('--terminal', '--focus', '--no-post-open')
        calls = [json.loads(line) for line in events.read_text().splitlines()]
        self.assertEqual(calls[-2:], [['reveal', '--window', 'editor'], ['focus', '--window', 'editor']])
        reader_index = next(i for i, call in enumerate(calls) if '--project' in call)
        self.assertLess(reader_index, len(calls) - 2)
        self.assertIn('--start-as', self.record()['args'])

    def test_reused_minimized_editor_is_restored_without_creating_another(self):
        events = self.desktop_fixture(reused=True)
        endpoint = self.root / f'runtime/workspace-editors/{os.getpid()}-fixture'
        endpoint.mkdir(parents=True)
        (endpoint / 'record.json').write_text(json.dumps({'pid': os.getpid(), 'project': str(self.project),
            'session': 'existing', 'endpoint': str(endpoint), 'protocol': 1}))
        (self.project / 'output/.latex').mkdir(parents=True)
        with (self.project / 'output/.latex/.main.watch.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.launch('--terminal', '--focus', '--no-post-open', '--session', 'existing')
        self.assertFalse(self.log.exists())
        calls = [json.loads(line) for line in events.read_text().splitlines()]
        self.assertEqual(calls[-2:], [['reveal', '--window', 'editor'], ['focus', '--window', 'editor']])

    def test_reused_editor_registers_with_the_shared_build_watcher(self):
        endpoint = self.root / f'runtime/workspace-editors/{os.getpid()}-fixture'
        endpoint.mkdir(parents=True)
        (endpoint / 'record.json').write_text(json.dumps({'pid': os.getpid(), 'project': str(self.project),
            'session': 'paired', 'endpoint': str(endpoint), 'protocol': 1}))
        (self.project / 'main.tex').write_text('\\documentclass{article}\n')
        (self.project / 'output/.latex').mkdir(parents=True)
        # A per-project watcher from an older Editor keeps building the project.
        with (self.project / 'output/.latex/.project.watch.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn('Reused editor', self.launch('--terminal', '--no-reader', '--session', 'paired'))
            self.assertFalse(self.log.exists())  # No duplicate desktop editor.
            self.wait_watcher_log(f'Registered {self.project} client editor:paired')
            self.launch('--terminal', '--no-reader', '--session', 'paired')
            self.wait_watcher_log(f'Registered {self.project} client editor:paired', count=2)
            status = json.loads(self.watcher('status', '--json'))
            self.assertEqual([(p['root'], p['clients']) for p in status['projects']],
                             [(str(self.project), ['editor:paired'])])
            self.assertEqual(self.watcher_log().count('serving from'), 1)

    def test_paper_open_with_directory_argument_from_outside_repo(self):
        output = self.launch(str(self.project), cwd=self.root)
        self.assertEqual(self.record()['args'], ['--new-window', str(self.project)])

    def test_paper_open_with_workspace_project_alias(self):
        wp = self.bin / 'workspace-project'
        wp.write_text(f'#!{sys.executable}\n' + '''import json, sys
if sys.argv[1] == 'resolve' and sys.argv[2] == 'my-alias':
    import os
    print(json.dumps({'id': 'test-proj', 'name': 'Test Paper', 'resolved_path': os.environ['LAUNCH_TARGET'], 'launcher': 'paper open'}))
    sys.exit(0)
sys.exit(1)
''')
        wp.chmod(0o755)
        env = dict(self.env, LAUNCH_TARGET=str(self.project))
        output = self.launch('my-alias', cwd=self.root, env=env)
        self.assertIn('Matched Test Paper', output)
        self.assertEqual(self.record()['args'], ['--new-window', str(self.project)])

    def test_only_successful_standalone_opens_promote_recents(self):
        helper = self.bin / 'workspace-project'
        helper.write_text(f'#!{sys.executable}\n' + '''import json, os, sys
with open(os.environ["CALL_LOG"], "a") as out:
    print(json.dumps(sys.argv[1:]), file=out)
if sys.argv[1] == "resolve":
    print(json.dumps({"name": "Paper", "resolved_path": os.environ["TARGET"]}))
''')
        helper.chmod(0o755)
        calls = self.root / 'calls'
        env = dict(self.env, TARGET=str(self.project), CALL_LOG=str(calls))
        self.launch('alias', '--read', 'missing.md', generic=True, env=env, ok=False)
        self.assertEqual([json.loads(s) for s in calls.read_text().splitlines()], [['resolve', 'alias', '--json']])
        self.launch('alias', env=env)
        # The CLI delegates the LRU update to a detached helper after success.
        import time
        deadline = time.monotonic() + 3
        while len(calls.read_text().splitlines()) < 3 and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertEqual(json.loads(calls.read_text().splitlines()[-1]), ['touch', str(self.project)])

    def register_editor(self, project):
        endpoint = self.root / f'runtime/workspace-editors/{os.getpid()}-fixture'
        endpoint.mkdir(parents=True)
        (endpoint / 'record.json').write_text(json.dumps({'pid': os.getpid(), 'project': str(project),
            'session': 'editor', 'endpoint': str(endpoint)}))

    def test_coordinated_paper_launch_reports_partial_delivery_and_defers_side_effects(self):
        marker = self.root / 'unexpected'
        config = self.root / 'config/project-open'
        config.mkdir(parents=True)
        (config / 'config.json').write_text(json.dumps({'post_open': ['touch', str(marker)]}))
        env = dict(self.env, WORKSPACE_FOCUS_LAUNCH='1', XDG_CONFIG_HOME=str(config.parent))
        self.register_editor(self.project)
        (self.project / 'main.tex').touch()
        helper = self.bin / 'workspace-project'
        helper.write_text(f'#!/bin/sh\ntouch {shlex.quote(str(marker))}\n')
        helper.chmod(0o755)
        reader = self.bin / 'workspace-read'
        reader.write_text('#!/bin/sh\necho "Reader offline" >&2\nexit 1\n')
        reader.chmod(0o755)
        output = self.launch(str(self.project), env=env, ok=False)
        self.assertEqual(self.record()['program'], 'kitty')
        receipt = json.loads(next(line for line in output.splitlines() if line.startswith('{"project_open"')))
        self.assertEqual(receipt, {'project_open': str(self.project), 'reader_error': 'Reader offline'})
        self.assertFalse(marker.exists())

    def test_coordinated_launch_rejects_an_editor_registered_elsewhere(self):
        self.register_editor(self.root)
        env = dict(self.env, WORKSPACE_FOCUS_LAUNCH='1')
        output = self.launch(str(self.project), generic=True, env=env, ok=False)
        self.assertIn('Editor did not register the requested project', output)

    def test_coordinated_library_launch_selects_the_entry_in_the_native_reader(self):
        self.register_editor(self.project)
        entry = self.project / 'README.md'
        entry.touch()
        env = dict(self.env, WORKSPACE_FOCUS_LAUNCH='1', PAPER_PDF_VIEWER='elsewhere')
        state = {'ok': True, 'activeProject': {'root': str(self.project)}, 'active': 0, 'tabs': [{'path': str(entry)}]}
        reader = self.bin / 'workspace-read'
        reader.write_text(f'#!/bin/sh\necho {shlex.quote(json.dumps(state))}\n')
        reader.chmod(0o755)
        output = self.launch(str(self.project), '--read', str(entry), generic=True, env=env)
        self.assertIn('"reader_error": ""', output)

    def test_coordinated_launch_rejects_the_wrong_document_in_the_right_project(self):
        self.register_editor(self.project)
        (self.project / 'main.tex').touch()
        env = dict(self.env, WORKSPACE_FOCUS_LAUNCH='1')
        state = {'ok': True, 'activeProject': {'root': str(self.project)}, 'active': 0, 'tabs': [{'path': 'other.pdf'}]}
        reader = self.bin / 'workspace-read'
        reader.write_text(f'#!/bin/sh\necho {shlex.quote(json.dumps(state))}\n')
        reader.chmod(0o755)
        output = self.launch(str(self.project), env=env, ok=False)
        self.assertIn('Reader did not select the requested document', output)

    def test_path_outside_every_project_is_rejected(self):
        wp = self.bin / 'workspace-project'
        # `resolve PATH --json` reports a Loose path with an empty root and no resolved_path.
        wp.write_text(f'#!{sys.executable}\n' + '''import json
print(json.dumps({'root': '', 'id': '', 'label': '', 'registered': False}))
''')
        wp.chmod(0o755)
        output = self.launch('/nonexistent/notes.txt', cwd=self.root, ok=False)
        self.assertIn("No project matches '/nonexistent/notes.txt'.", output)
        self.assertFalse(self.log.exists())

    def test_paper_open_hot_delegates_to_workspace_project(self):
        wp = self.bin / 'workspace-project'
        wp.write_text(f'#!{sys.executable}\n' + '''import sys
if sys.argv[1] == 'hot':
    print("MOCK HOT PROJECTS LIST")
    sys.exit(0)
sys.exit(1)
''')
        wp.chmod(0o755)
        output = self.launch('--hot', cwd=self.root)
        self.assertIn('MOCK HOT PROJECTS LIST', output)


if __name__ == '__main__':
    unittest.main()
