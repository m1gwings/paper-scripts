"""Open a local project in a graphical editor or a Kitty/Micro workspace."""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
from project_metadata import metadata
from project_workspace import prepare, register


SESSION = """layout fat:bias=74
launch --title Editor micro
focus
launch --title Shell
"""

# Apply only to windows opened by this launcher; keep global Kitty settings intact.
KITTY_OVERRIDES = [
    'allow_remote_control=socket-only',
    'enabled_layouts=fat:bias=74,stack',
    'window_padding_width=4 14',
    'map ctrl+alt+left neighboring_window left',
    'map ctrl+alt+right neighboring_window right',
    'map ctrl+alt+up neighboring_window up',
    'map ctrl+alt+down neighboring_window down',
    'map ctrl+shift+enter launch --cwd=current',
    'map ctrl+shift+z toggle_layout stack',
    # Let Micro select document text; Kitty must not select across its panes.
    'mouse_map shift+left press grabbed',
    'mouse_map shift+left click grabbed',
    'mouse_map shift+left doublepress grabbed',
    'mouse_map shift+left triplepress grabbed',
    'window_border_width=2',
]


SESSION_POLL_INTERVAL = 0.015

# The single Editor hides the tab of parked project panes and bounds every
# pane's scrollback (Kitty cannot resize one window's history at runtime).
SINGLE_KITTY_OVERRIDES = ['tab_bar_filter=not var:workspace_parked', 'scrollback_lines=2000',
                          'scrollback_pager_history_size=0']


def single_session(root, name, files=(), line=1, column=1):
    """Startup session of the single Editor: Micro, the project's shell and, for LaTeX, Build."""
    micro = ['micro', f'+{max(1, line)}:{max(1, column)}', *files] if files else ['micro']
    lines = ['new_tab Editor', 'layout fat:bias=74',
             'launch ' + shlex.join(['--title', 'Editor', '--var', 'workspace_role=editor',
                                     '--var', f'workspace_project_active={root}',
                                     '--var', f'workspace_project_name={name}', *micro]),
             'focus',
             'launch ' + shlex.join(['--title', 'Shell', '--cwd', root, '--var', 'workspace_role=shell',
                                     '--var', f'workspace_project={root}'])]
    if (Path(root) / '.paper/config.json').is_file() or (Path(root) / 'main.tex').is_file():
        lines += build_tab(root)
    return '\n'.join(lines) + '\n'


def build_tab(root):
    """Session lines of the Build tab, which follows the shared watcher's log (editor_shells.start_build_view)."""
    log = str(Path(root) / 'output/.latex/.watch.log')
    return ['new_tab Build', 'launch ' + shlex.join([
        '--title', 'Build', '--var', 'workspace_role=build', '--var', f'workspace_project={root}',
        'bash', '-c', 'exec tail -n 200 -F -- "$1" 2>/dev/null', 'build', log])]


def single_editor_micro(timeout=5):
    """The single Editor's Micro mailbox, waiting briefly while it starts."""
    from project_workspace import EDITOR_ID
    from workspace_edit import live
    deadline = time.monotonic() + timeout
    while True:
        found = [r for r in live() if r.get('session') == EDITOR_ID]
        if found or time.monotonic() >= deadline:
            return found[0] if found else None
        time.sleep(.05)


def remembered_window(value=None):
    from project_workspace import runtime_directory
    path = runtime_directory() / 'editor.window'
    if value is not None:
        path.write_text(value)
        return value
    try:
        return path.read_text().strip() or None
    except OSError:
        return None


def open_single(args, *, directory, paper, name, source, pdf, reading, kitty, mark, reader_for, reader_and_place):
    """Route the project into the one Editor window, starting it if absent."""
    import fcntl
    from project_workspace import EDITOR_ID, activate, editor_record, register, runtime_directory, watch
    root = str(directory)
    title = 'Editor'
    files = [str(Path(f).expanduser().resolve()) for f in args.file]
    if reading and not files:
        files = [str(reading)]
    default = (directory / source).resolve()
    no_reader = args.no_reader or not paper
    need_reader = bool(paper and not args.no_reader and (default.is_file() or pdf.is_file()))
    phased = args.no_post_open or phased_open()
    with (runtime_directory() / 'editor.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        record = editor_record()
        if record is None:
            return start_single(args, directory=directory, paper=paper, name=name, files=files or (
                [str(default)] if default.is_file() else []), kitty=kitty, mark=mark, reader_for=reader_for,
                reader_and_place=reader_and_place, need_reader=need_reader, reading=reading, phased=phased)
    micro = single_editor_micro()
    if micro is None:
        raise ValueError('The Editor is running without its Micro pane; close it and reopen the project.')
    from workspace_edit import send
    if files and not reading:
        for file in files:
            send(micro, file, max(1, args.line), max(1, args.column))
    elif not reading:
        if default.is_file() and not any(Path(f).is_relative_to(directory) for f in micro.get('files', [])):
            send(micro, str(default), 1, 1)
        else:
            send(micro, root, action='show-project')
    if not reading:
        activate(record, root, name)
    if paper:
        watch('register', root, record.get('pid'))
    mark('editor_activated')

    def reveal(*, phase=None, focus=False, place=True):
        bridge = shutil.which('workspace-desktop')
        window = None
        if bridge:
            from desktop_launch import single_window
            window = remembered_window(single_window(title, remembered_window()))
        if place and not args.no_post_open:
            post_open(directory, EDITOR_ID, name, no_reader, phase=phase if phased else None, window=window)
        pane = micro.get('kitty_window', '')
        if pane.isdecimal():
            from project_workspace import remote
            if focus and not bridge:
                remote(record, 'focus-window', '--match', 'id:' + pane)
            else:
                remote(record, 'kitten', '--match', 'id:' + pane, str(Path(__file__).with_name('kitty_reveal.py')))
        elif focus and not bridge:
            raise ValueError('Cannot identify the Editor pane for activation.')
        if bridge:
            from desktop_launch import present
            present(window, focus=focus)
        mark('editor_revealed')

    if reading:
        reader_and_place(EDITOR_ID)
    elif not phased:
        reader_for(EDITOR_ID)  # A hook without phase support places once, after Reader.
        reveal(focus=args.focus)
    elif need_reader:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=1) as workers:
            pending = workers.submit(reader_and_place, EDITOR_ID)
            reveal(phase='editor', focus=args.focus)
            pending.result()
    else:
        reveal(phase='editor', focus=args.focus)
    print(f'Opened {name} in Editor.')
    mark('complete')
    return 0


def start_single(args, *, directory, paper, name, files, kitty, mark, reader_for, reader_and_place, need_reader, reading,
                 phased):
    import tempfile
    from project_workspace import EDITOR_ID, register, runtime_directory, watch
    root = str(directory)
    title = 'Editor'
    record = {'id': EDITOR_ID, 'root': '', 'name': 'Editor', 'single': True,
              'socket': str(runtime_directory() / (EDITOR_ID + '.sock')), 'created': time.time()}
    cosmic = 'COSMIC' in os.environ.get('XDG_CURRENT_DESKTOP', '').upper().split(':')
    want_staged = bool(reading) or not args.focus or cosmic
    existing_windows = None
    if want_staged:
        from desktop_launch import snapshot
        existing_windows = snapshot()
    staged = want_staged and (sys.platform != 'darwin' or existing_windows is not None)
    class_flags = [] if sys.platform == 'darwin' else ['--class', 'workspace-editor', '--name', 'workspace-editor']
    command = [kitty, '--listen-on', 'unix:' + record['socket'], '--directory', root,
               *class_flags, '--title', title, '--session', '-']
    if staged:
        command += ['--start-as', 'minimized']
        if cosmic:
            helper = Path(__file__).with_name('kitty_passive.py')
            command[1:1] = ['+runpy', f'import runpy; runpy.run_path({str(helper)!r}, run_name="__main__")']
    for override in KITTY_OVERRIDES + SINGLE_KITTY_OVERRIDES:
        command.extend(['--override', override])
    toggle = shlex.join([sys.executable, str(Path(__file__).with_name('project_workspace.py')), 'toggle',
                         '--workspace', EDITOR_ID])
    command.extend(['--override', 'map ctrl+grave launch --type=background ' + toggle])
    env = os.environ.copy()
    if staged:
        env.pop('XDG_ACTIVATION_TOKEN', None)
        env.pop('DESKTOP_STARTUP_ID', None)
    env.update(PROJECT_WORKSPACE_NAME=name, PROJECT_WORKSPACE_ROOT=root, PROJECT_WORKSPACE_ID=EDITOR_ID,
               WORKSPACE_EDITOR_PROJECT_HOOK=str(Path(__file__).with_name('editor_hook.py')))
    for variable in ('NO_COLOR', 'CODEX_CI'):
        env.pop(variable, None)
    state = Path(env.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'project-open'
    state.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w+', prefix='kitty-', suffix='.log', dir=state, delete=False) as log:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=log, stderr=log, text=True,
                                   cwd=directory, env=env, start_new_session=True)
        try:
            register(record, process.pid)
        except Exception:
            process.terminate()
            raise
        start_session(process, single_session(root, name, files, args.line, args.column), record['socket'])
        mark('kitty_socket_ready')
        if process.poll() is not None and process.returncode:
            log.seek(0)
            print(log.read(), file=sys.stderr, end='')
            print(f'Kitty startup log: {log.name}', file=sys.stderr)
            return process.returncode
    if args.managed:
        # A Kitty control socket alone cannot confirm that Micro started.
        editor = single_editor_micro()
        if not editor or editor.get('project') != root:
            raise ValueError('The Editor did not register the requested project.')
    if paper:
        watch('register', root, process.pid)

    def reveal(phase=None):
        phase = phase if phased else None
        if not staged:
            if not args.no_post_open:
                post_open(directory, EDITOR_ID, name, args.no_reader or not paper, phase=phase)
            return None
        from desktop_launch import present, wait_new
        window = wait_new(existing_windows, 'workspace-editor', title)
        mark('editor_mapped')
        if window:
            remembered_window(window)
        if not args.no_post_open:
            post_open(directory, EDITOR_ID, name, args.no_reader or not paper, phase=phase, window=window)
        if window is None:
            if args.focus:
                raise ValueError('Editor did not become available for activation; project remains open.')
            print('Editor started minimized; workspace-desktop reveal is required to show it '
                  'without changing keyboard focus.', file=sys.stderr)
            return None
        if not reading:
            present(window, focus=False)
            mark('editor_revealed')
        return window

    window = None
    if reading:
        reveal(phase='editor')
        reader_and_place(EDITOR_ID)
    elif not phased:
        reader_for(EDITOR_ID)
        window = reveal()
    elif need_reader:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=1) as workers:
            pending = workers.submit(reader_and_place, EDITOR_ID)
            window = reveal(phase='editor')
            pending.result()
    else:
        window = reveal(phase='editor')
    if args.focus and not reading and window:
        from desktop_launch import present
        present(window, focus=True)
    mark('complete')
    return 0


def start_session(process, session, address):
    """Deliver the session and stop waiting as soon as Kitty accepts control.

    communicate's timeout is a failure-detection budget, not a startup delay.
    Keep checking early exits while a slow Kitty has not created its socket.
    """
    deadline = time.monotonic() + 1
    try:
        process.communicate(session, timeout=SESSION_POLL_INTERVAL)
    except subprocess.TimeoutExpired:
        while not Path(address).is_socket():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            try:
                process.communicate(timeout=min(SESSION_POLL_INTERVAL, remaining))
                return
            except subprocess.TimeoutExpired:
                pass


def phased_open():
    config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'project-open/config.json'
    try:
        value = json.loads(config.read_text())
        return not value.get('post_open') or value.get('phased_open') is True
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False


def post_open(directory, identifier, label, no_reader=False, *, phase=None, window=None, reader=None):
    """Run one optional user-level hook; never load commands from a project."""
    config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'project-open/config.json'
    try:
        if not config.is_file():
            return
        command = json.loads(config.read_text()).get('post_open', [])
        if not command:
            return
        if not isinstance(command, list) or not all(isinstance(part, str) and part for part in command):
            raise ValueError('post_open must be a nonempty command argument array')
        extra = ['--phase', phase] if phase else []
        if phase and window: extra += ['--editor-window', window]
        if phase and reader and reader.get('windowTitle'):
            extra += ['--reader-title', reader['windowTitle']]
        if phase and reader and reader.get('desktopWindow'):
            extra += ['--reader-window', reader['desktopWindow']]
        from project_workspace import EDITOR_ID
        editor_title = 'Editor' if identifier == EDITOR_ID else f'Editor — {label}'
        result = subprocess.run([*command, '--project', str(directory), '--session', identifier,
                                 '--editor-title', editor_title,
                                 *extra,
                                 *(['--no-reader'] if no_reader else [])],
                                capture_output=True, text=True, timeout=20)
        if result.stdout:
            print(result.stdout, end='')
        if result.returncode:
            print('Project opened; placement hook incomplete: ' + result.stderr.strip(), file=sys.stderr)
        elif result.stderr:
            print(result.stderr, end='', file=sys.stderr)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'Project opened; post-open hook unavailable: {error}', file=sys.stderr)


def fail(message, hint=None, details=None, code=2):
    """An expected failure, printed the house way by cli_ui (loaded only now)."""
    from cli_ui import Fail
    raise Fail(message, hint=hint, details=details, code=code)


def resolve_target(target, paper, parser):
    """Resolve an explicit directory path, fuzzy query/alias, or default directory."""
    if target:
        cand = Path(target).expanduser()
        if cand.is_dir():
            directory = cand.resolve()
        else:
            wp = shutil.which('workspace-project')
            if wp:
                res = subprocess.run([wp, 'resolve', target, '--json'],
                                     capture_output=True, text=True)
                if res.returncode == 0:
                    try:
                        info = json.loads(res.stdout)
                        if not info.get('resolved_path'):  # a path outside every project
                            fail(f"No project matches '{target}'.", hint=f'{parser.prog} --list shows every project')
                        directory = Path(info['resolved_path'])
                        if not directory.is_dir():
                            fail(f"Matched project path does not exist: {directory}",
                                 hint='update its path in project-registry.yaml', code=1)
                        print(f"Matched {info['name']} ({directory})")
                    except (ValueError, KeyError, TypeError) as e:
                        fail(f"Cannot read workspace-project's answer: {e}", code=1)
                elif res.returncode == 2:
                    lines = res.stderr.strip().splitlines()
                    fail((lines[0].rstrip(':') + '.') if lines else f"Ambiguous query '{target}'.",
                         hint='pass the project ID or alias', details=[line.strip() for line in lines[1:]])
                else:
                    fail(f"No project matches '{target}'.", hint=f'{parser.prog} --list shows every project')
            else:
                fail(f"Not a directory: {target}", hint='install agents-config for project names and aliases')
    else:
        if paper:
            directory = Path.cwd()
        else:
            directory = Path('.').expanduser().resolve()

    if paper:
        if not shutil.which('git'):
            parser.error("Required command 'git' is not installed.")
        result = subprocess.run(['git', '-C', str(directory), 'rev-parse', '--show-toplevel'],
                                text=True, capture_output=True)
        if result.returncode:
            parser.error(f'Not inside a Git repository: {directory}')
        # Git adds one trailing newline. Preserve whitespace in the directory name.
        directory = Path(result.stdout.removesuffix('\n'))

    return directory


def run(argv=None):
    started = time.monotonic()
    trace = os.environ.get('WORKSPACE_STARTUP_TRACE')
    def mark(stage):
        if not trace:
            return
        try:
            fd = os.open(trace, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, 'w') as stream:
                stream.write(json.dumps({'stage': stage, 'ms': round((time.monotonic() - started) * 1000, 2),
                                         'pid': os.getpid()}) + '\n')
        except OSError:
            pass  # Optional diagnostics cannot prevent a project from opening.
    argv = list(sys.argv[1:] if argv is None else argv)
    paper = bool(argv and argv[0] == '--paper')
    if paper:
        argv.pop(0)
    parser = argparse.ArgumentParser(
        prog='paper open' if paper else 'project-open',
        description='Open a project in Kitty with Micro and a project shell, or in VS Code.',
        epilog=("Default: PAPER_EDITOR, then Git's paper.editor, then vscode. "
                "Set with: git config --global paper.editor terminal") if paper else
               'Defaults to terminal. Click a pane to focus it; Ctrl+Shift+Z zooms/restores it.')
    editors = parser.add_mutually_exclusive_group()
    editors.add_argument('--terminal', action='store_const', const='terminal', dest='editor')
    editors.add_argument('--vscode', action='store_const', const='vscode', dest='editor')
    parser.add_argument('--file', action='append', default=[], help='open a file in the editor (repeatable)')
    parser.add_argument('--line', type=int, default=1)
    parser.add_argument('--column', type=int, default=1)
    parser.add_argument('--session', help='explicit paired editor/reader workspace ID')
    parser.add_argument('--new', action='store_true', help='open a separate per-project Editor window')
    parser.add_argument('--no-reader', action='store_true', help='open only the editor/build workspace')
    parser.add_argument('--no-post-open', action='store_true', help='skip the optional personal placement hook')
    parser.add_argument('--focus', action='store_true', help='reveal and activate the new or existing Editor after project setup')
    parser.add_argument('--read', metavar='FILE', help='open a Markdown file in Reader with a paired, minimized Editor; --focus activates Reader')
    parser.add_argument('--hot', action='store_true', help='list hot projects from registry cache')
    parser.add_argument('--list', action='store_true', help='list all projects in registry')
    parser.add_argument('directory', nargs='?', default=None, help='project directory, ID, or alias (default: current)')
    args = parser.parse_args(argv)

    if args.hot:
        wp = shutil.which('workspace-project')
        if wp:
            return subprocess.run([wp, 'hot']).returncode
        fail('workspace-project is not installed.', hint='install agents-config (bootstrap.sh)', code=1)

    if args.list:
        wp = shutil.which('workspace-project')
        if wp:
            return subprocess.run([wp, 'list']).returncode
        fail('workspace-project is not installed.', hint='install agents-config (bootstrap.sh)', code=1)

    directory = resolve_target(args.directory, paper, parser)
    # workspace-focus owns placement and recents for the whole operation, including
    # library launchers that delegate through project-open. Never inherit this in Kitty.
    args.managed = os.environ.pop('WORKSPACE_FOCUS_LAUNCH', '') == '1'
    if args.managed:
        args.editor = 'terminal'
        args.no_post_open = True
    delivery = {}
    code = open_target(directory, args, parser, paper, mark, delivery)
    if args.managed and not code:
        # A successful Editor start can still leave the requested document unopened.
        if paper or args.read:
            delivery.setdefault('reader', 'No document available for Reader.')
        print(json.dumps({'project_open': str(directory), 'reader_error': delivery.get('reader')}))
        return int(bool(delivery.get('reader')))
    if not code and not delivery.get('reader'):
        wp = shutil.which('workspace-project')
        if wp:
            try:
                subprocess.Popen([wp, 'touch', str(directory)], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError:
                pass
    return code


def open_target(directory, args, parser, paper, mark, delivery):
    reading = None
    if args.read:
        if paper or args.no_reader or args.editor == 'vscode':
            parser.error('--read requires a terminal project with Reader enabled.')
        reading = Path(args.read).expanduser()
        reading = (directory / reading).resolve()
        if not reading.is_file() or reading.suffix.lower() != '.md' or not reading.is_relative_to(directory):
            parser.error('--read must name an existing Markdown file inside the project.')
        if not shutil.which('workspace-read'):
            parser.error('--read requires workspace-read.')
    mark('project_resolved')

    if paper:
        configured = ''
        if not args.editor and not os.environ.get('PAPER_EDITOR'):
            result = subprocess.run(['git', 'config', '--get', 'paper.editor'],
                                    cwd=str(directory), text=True, capture_output=True)
            if result.returncode not in (0, 1):
                parser.error(result.stderr.strip() or 'Cannot read paper.editor.')
            configured = result.stdout.strip()
        editor = args.editor or os.environ.get('PAPER_EDITOR') or configured or 'vscode'
    else:
        editor = args.editor or 'terminal'

    if not directory.is_dir():
        parser.error(f'Not a directory: {directory}')
    if editor not in ('terminal', 'vscode'):
        parser.error('Editor must be terminal or vscode (check PAPER_EDITOR and paper.editor).')

    kitty = os.environ.get('PROJECT_KITTY')
    if not kitty and sys.platform == 'darwin':
        editor_app_kitty = Path.home() / 'Applications/Editor.app/Contents/MacOS/kitty'
        if editor_app_kitty.is_file() and os.access(editor_app_kitty, os.X_OK):
            kitty = str(editor_app_kitty)
    if not kitty:
        kitty = 'workspace-kitty' if shutil.which('workspace-kitty') else 'kitty'
    required = (kitty, 'micro') if editor == 'terminal' else ('code',)
    for command in required:
        if not shutil.which(command):
            parser.error(f"Required command '{command}' is not installed.")

    if editor == 'vscode':
        return subprocess.run(['code', '--new-window', str(directory)]).returncode

    try:
        info = metadata(directory)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    label = info['project_name']
    component = info['document_type'] or ('paper' if paper else '')
    if component:
        label += ' · ' + component.capitalize()
    source = Path(info['root_tex'])
    if source.is_absolute() or '..' in source.parts or source.suffix != '.tex':
        parser.error('root_tex must be a relative .tex path inside the project.')
    pdf = directory / 'output' / source.with_suffix('.pdf')
    def reader_for(identifier):
        if reading or (paper and not args.no_reader and ((directory / source).is_file() or pdf.is_file())):
            try:
                from viewer import open_pdf
                state = open_pdf(reading or pdf, directory, identifier,
                                 focus=bool(reading and args.focus), native_only=args.managed)
                if args.managed:
                    if not isinstance(state, dict) or not state.get('ok'):
                        raise ValueError('Reader did not confirm the requested document.')
                    project = state.get('activeProject')
                    if not isinstance(project, dict) or project.get('root') != str(directory):
                        raise ValueError('Reader did not select the requested project.')
                    index, tabs = state.get('active'), state.get('tabs')
                    if not (isinstance(index, int) and isinstance(tabs, list) and 0 <= index < len(tabs)
                            and isinstance(tabs[index], dict) and tabs[index].get('path') == str((reading or pdf).resolve())):
                        raise ValueError('Reader did not select the requested document.')
                delivery['reader'] = ''
                mark('reader_ready')
                return state
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                delivery['reader'] = str(error) or 'Reader failed.'
                if reading and not args.managed:
                    raise
                print(f'Editor remains available; PDF reader: {error}', file=sys.stderr)
    independent = args.no_post_open or phased_open()
    def reader_and_place(identifier):
        state = reader_for(identifier)
        if state and not args.no_post_open:
            post_open(directory, identifier, label, phase='reader', reader=state)

    from workspace_edit import live
    legacy_session = args.session and any(r['session'] == args.session and r['project'] == str(directory)
                                          for r in live())
    if not args.new and not legacy_session:
        return open_single(args, directory=directory, paper=paper, name=info['project_name'], source=source,
                           pdf=pdf, reading=reading, kitty=kitty, mark=mark, reader_for=reader_for,
                           reader_and_place=reader_and_place)
    if not args.new:
        from workspace_edit import live, send
        matches = [r for r in live() if r['project'] == str(directory) and
                   (not args.session or args.session == r['session'])]
        if len(matches) > 1:
            parser.error('Multiple editors match; select --session or use --new.')
        if matches:
            if reading:
                from desktop_launch import existing_window, desktop
                # Do not switch/reload existing buffers merely to enter the library.
                window = existing_window('workspace-editor', f'Editor — {label}')
                if not args.no_post_open:
                    post_open(directory, matches[0]['session'], label, phase='editor', window=window)
                reader_and_place(matches[0]['session'])
                if not desktop('minimize', '--window', window).get('ok'):
                    raise ValueError('Reader opened, but the paired Editor could not be minimized.')
                print(f'Reused editor workspace {matches[0]["session"]}.')
                return 0
            for file in args.file:
                send(matches[0], file, max(1, args.line), max(1, args.column))
            if paper and (directory / source).is_file():
                from project_workspace import watch
                watch('register', directory, matches[0].get('pid'), workspace=matches[0]['session'])
            def reveal_reused(*, phase=None, activate=False, place=True):
                bridge = shutil.which('workspace-desktop')
                if bridge:
                    from desktop_launch import existing_window, present as desktop_present
                window = existing_window('workspace-editor', f'Editor — {label}') if bridge else None
                if place and not args.no_post_open:
                    post_open(directory, matches[0]['session'], label, args.no_reader or not paper, phase=phase, window=window)
                if bridge or args.focus:
                    # A reused workspace may be minimized or showing its Build tab.
                    # Select the exact registered Editor pane without opening files
                    # or changing any buffer/cursor, then restore its desktop window.
                    record = matches[0]
                    pane = record.get('kitty_window', '')
                    if pane.isdecimal():
                        from project_workspace import live_workspaces, remote
                        managed = [w for w in live_workspaces(session=record['session'], inspect_tabs=False)
                                   if w['id'] == record['session'] and w['root'] == str(directory)]
                        if len(managed) != 1:
                            raise ValueError('The selected Editor workspace closed during opening.')
                        if activate and not bridge:
                            remote(managed[0], 'focus-window', '--match', 'id:' + pane)
                        else:
                            remote(managed[0], 'kitten', '--match', 'id:' + pane,
                                   str(Path(__file__).with_name('kitty_reveal.py')))
                    elif activate and not bridge:
                        raise ValueError('Cannot identify the existing Editor pane for activation.')
                    if bridge:
                        desktop_present(window, focus=activate)
                mark('editor_revealed')
                return window
            if independent:
                need_reader = bool(paper and not args.no_reader and ((directory / source).is_file() or pdf.is_file()))
                if need_reader:
                    from concurrent.futures import ThreadPoolExecutor
                    with ThreadPoolExecutor(max_workers=1) as workers:
                        pending = workers.submit(reader_and_place, matches[0]['session'])
                        window = reveal_reused(phase='editor')
                        pending.result()
                else:
                    window = reveal_reused(phase='editor')
                if args.focus:
                    if window:
                        from desktop_launch import present as desktop_present
                        desktop_present(window, focus=True)
                    else:
                        reveal_reused(activate=True, place=False)
            else:
                reader_for(matches[0]['session'])
                reveal_reused(activate=args.focus)
            print(f'Reused editor workspace {matches[0]["session"]}.')
            mark('complete')
            return 0
    tab_title = (component.capitalize() if component else ('Paper' if paper else 'Editor'))
    session = f'new_tab {tab_title}\n' + SESSION
    if reading and not args.file:
        args.file = [str(reading)]
    elif not args.file and (directory / source).is_file():
        args.file = [str((directory / source).resolve())]
    if args.file:
        files = [str(Path(file).expanduser().resolve()) for file in args.file]
        location = f'+{max(1, args.line)}:{max(1, args.column)}'
        session = session.replace('launch --title Editor micro',
                                  'launch --title Editor ' + shlex.join(['micro', location, *files]))
    if paper:
        session += '\n'.join(build_tab(str(directory))) + '\n'
    workspace = prepare(directory, label, args.session)
    cosmic = 'COSMIC' in os.environ.get('XDG_CURRENT_DESKTOP', '').upper().split(':')
    # On COSMIC, stage the window without activation so the placement hook can
    # move it to its intended monitor. Explicit activation happens last.
    want_staged = bool(reading) or not args.focus or cosmic
    if want_staged:
        from desktop_launch import snapshot as desktop_snapshot, wait_new as desktop_wait, present as desktop_present
        existing_windows = desktop_snapshot()
    else:
        existing_windows = None
    staged = want_staged and (sys.platform != 'darwin' or existing_windows is not None)
    class_flags = [] if sys.platform == 'darwin' else ['--class', 'workspace-editor', '--name', 'workspace-editor']
    command = [kitty, '--listen-on', 'unix:' + workspace['socket'], '--directory', str(directory),
               *class_flags, '--title', f'Editor — {label}', '--session', '-']
    if staged:
        command += ['--start-as', 'minimized']
        if cosmic:
            helper = Path(__file__).with_name('kitty_passive.py')
            command[1:1] = ['+runpy', f'import runpy; runpy.run_path({str(helper)!r}, run_name="__main__")']
    for override in KITTY_OVERRIDES:
        command.extend(['--override', override])
    toggle = shlex.join([sys.executable, str(Path(__file__).with_name('project_workspace.py')), 'toggle',
                        '--workspace', workspace['id']])
    command.extend(['--override', 'map ctrl+grave launch --type=background ' + toggle])
    env = os.environ.copy()
    if staged:
        env.pop('XDG_ACTIVATION_TOKEN', None)
        env.pop('DESKTOP_STARTUP_ID', None)
    env['PROJECT_WORKSPACE_NAME'] = label
    env['PROJECT_WORKSPACE_ROOT'] = str(directory)
    env['PROJECT_WORKSPACE_ID'] = workspace['id']
    for name in ('NO_COLOR', 'CODEX_CI'):
        env.pop(name, None)
    # Kitty's --detach can return success before parsing a broken session.
    # Detach the process ourselves and report failures during initial startup.
    import tempfile
    state = Path(env.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'project-open'
    state.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w+', prefix='kitty-', suffix='.log',
                                     dir=state, delete=False) as log:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=log, stderr=log,
                                   text=True, cwd=directory, env=env, start_new_session=True)
        try:
            register(workspace, process.pid)
        except Exception:
            process.terminate()
            try: process.communicate(timeout=2)
            except subprocess.TimeoutExpired: process.kill(); process.communicate()
            raise
        def reveal_editor(phase=None, focus=None):
            activate = args.focus if focus is None else focus
            if not staged:
                if not args.no_post_open: post_open(directory, workspace['id'], label, args.no_reader or not paper, phase=phase)
                return
            try:
                window = desktop_wait(existing_windows, 'workspace-editor', f'Editor — {label}')
                mark('editor_mapped')
                if not args.no_post_open: post_open(directory, workspace['id'], label, args.no_reader or not paper, phase=phase, window=window)
                if window is not None:
                    desktop_present(window, focus=activate)
                    mark('editor_revealed')
                    return window
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                if args.focus:
                    raise ValueError(f'Editor could not be restored: {error}') from error
                print(f'Editor passive reveal: {error}', file=sys.stderr)
            if args.focus:
                raise ValueError('Editor did not become available for activation; project remains open.')
            print('Editor started minimized; workspace-desktop reveal is required to show it without changing keyboard focus.', file=sys.stderr)
        def finish_open():
            if reading:
                # Stage/place the paired Editor but leave it minimized until an
                # explicit Reader source-navigation request reveals it.
                window = desktop_wait(existing_windows, 'workspace-editor', f'Editor — {label}')
                if not args.no_post_open:
                    post_open(directory, workspace['id'], label, phase='editor', window=window)
                reader_and_place(workspace['id'])
                mark('complete')
                return
            if independent:
                need_reader = bool(paper and not args.no_reader and ((directory / source).is_file() or pdf.is_file()))
                if need_reader:
                    from concurrent.futures import ThreadPoolExecutor
                    # Each app can become usable while the other initializes. Only
                    # hooks declaring phase support receive separate placement calls.
                    with ThreadPoolExecutor(max_workers=1) as workers:
                        pending = workers.submit(reader_and_place, workspace['id'])
                        window = reveal_editor(phase='editor', focus=False)
                        pending.result()
                else:
                    window = reveal_editor(phase='editor', focus=False)
                if args.focus and window:
                    desktop_present(window, focus=True)
            else:
                # Existing third-party hooks retain their once-per-open contract.
                reader_for(workspace['id'])
                reveal_editor()
            mark('complete')
        start_session(process, session, workspace['socket'])
        mark('kitty_socket_ready')
        def watch_builds():
            if paper:
                from project_workspace import watch
                watch('register', directory, process.pid, workspace=workspace['id'])
        if process.poll() is None:
            finish_open()
            watch_builds()
            return 0
        if process.returncode:
            log.seek(0)
            print(log.read(), file=sys.stderr, end='')
            print(f'Kitty startup log: {log.name}', file=sys.stderr)
        else:
            finish_open()
            watch_builds()
        return process.returncode


if __name__ == '__main__':
    try:
        sys.exit(run())
    except (Exception, KeyboardInterrupt) as error:
        from cli_ui import Fail, ui  # Imported on failure only: these commands are latency-sensitive.
        if isinstance(error, (OSError, ValueError, subprocess.SubprocessError)) \
                and not isinstance(error, BrokenPipeError):
            error = Fail(str(error))

        def reraise():
            raise error
        sys.exit(ui.main(reraise, 'paper open' if sys.argv[1:2] == ['--paper'] else 'project-open'))
