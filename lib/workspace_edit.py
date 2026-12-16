"""Launch or address the independent Micro editor through a private mailbox.

Read live buffers and apply version-checked, undoable edits without saving.
Micro consumes requests on its event loop; no keyboard or arbitrary code is injected.
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import time


MAX_EDIT_BYTES = 16 * 1024 * 1024


def runtime():
    base = Path(os.environ.get('XDG_RUNTIME_DIR') or f'/tmp/workspace-{os.getuid()}')
    directory = base / 'workspace-editors'
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError('Editor runtime must be a directory owned by this user.')
    directory.chmod(0o700)
    return directory


def register(pid, project, session):
    directory = runtime() / f'{pid}-{secrets.token_hex(6)}'
    directory.mkdir(mode=0o700)
    record = {'pid': pid, 'project': str(Path(project).resolve()),
              'session': session or f'micro-{pid}', 'endpoint': str(directory), 'protocol': 2,
              'kitty_window': os.environ.get('KITTY_WINDOW_ID', '')}
    record_path = directory / 'record.json'
    record_path.write_text(json.dumps(record) + '\n')
    record_path.chmod(0o600)
    print(directory)


def live():
    records = []
    for directory in runtime().iterdir():
        try:
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                continue
            record = json.loads((directory / 'record.json').read_text())
            if record['endpoint'] != str(directory) or int(directory.name.split('-')[0]) != record['pid']:
                continue
            os.kill(record['pid'], 0)
            structured = directory / 'state.json'
            if structured.exists():
                record.update(json.loads(structured.read_text()))
            state = directory / 'state'
            if state.exists():
                fields = state.read_text().splitlines()
                record.update(path=fields[0] if fields else '',
                              line=int(fields[1]) if len(fields) > 1 else 1,
                              column=int(fields[2]) if len(fields) > 2 else 1,
                              files=fields[3:])
            records.append(record)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return records


def send(record, path, line=0, column=1, *, action="open", end_line=0, top_line=0,
         highlight=False, if_open=False, if_clean=False, discard=False, expected_version="", edits=None, select_end_line=0, select_end_column=0, navigation=False):
    path = str(Path(path).expanduser().resolve()) if path else ''
    if any(c in path for c in '\n\r\0'):
        raise ValueError('Newlines and NUL are not supported in editor file paths.')
    endpoint = Path(record['endpoint'])
    name = secrets.token_hex(12)
    pending = endpoint / (name + '.pending')
    if action not in ('open', 'view', 'status', 'reload', 'reload-ui', 'read', 'apply', 'save', 'show-project'):
        raise ValueError('Unsupported editor action.')
    fields = [action, path, line, column, end_line, top_line, int(highlight), int(if_open),
              int(if_clean), int(discard), expected_version]
    fields += [int(time.time() * 1000) + (700 if navigation else 4500), len(edits or [])]
    payload = bytearray(('\n'.join(map(str, fields)) + '\n').encode())
    for edit in edits or []:
        text = edit['text'].encode()
        points = [edit['start']['line'], edit['start']['column'], edit['end']['line'], edit['end']['column'], len(text)]
        payload.extend(('\n'.join(map(str, points)) + '\n').encode())
        payload.extend(text)
        payload.append(10)
    payload.extend(f"{select_end_line}\n{select_end_column}\n{int(navigation)}\n".encode())
    pending.write_bytes(payload)
    pending.chmod(0o600)
    pending.rename(endpoint / (name + '.request'))
    response = endpoint / (name + '.done')
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if response.exists():
            result = response.read_text().strip()
            response.unlink()
            if result == 'ok' or result.startswith('{'):
                value = {'ok': True} if result == 'ok' else json.loads(result)
                if value.get('ok'):
                    if action == 'show-project' and value.get('project') != path:
                        raise ValueError('Editor did not confirm the requested project.')
                    return value
            raise ValueError(result or 'Editor rejected the request.')
        time.sleep(.005)
    (endpoint / (name + '.request')).unlink(missing_ok=True)
    raise ValueError('Editor did not acknowledge the request; no keyboard input was sent.')


def load_edits(path):
    if path == '-':
        raw = sys.stdin.buffer.read(MAX_EDIT_BYTES + 1)
    else:
        with Path(path).open('rb') as source:
            raw = source.read(MAX_EDIT_BYTES + 1)
    if len(raw) > MAX_EDIT_BYTES:
        raise ValueError('Edits are limited to 16 MiB.')
    edits = json.loads(raw.decode('utf-8'))
    if not isinstance(edits, list) or not 1 <= len(edits) <= 1000:
        raise ValueError('Pass a JSON array of 1–1000 edits.')
    previous = None
    previous_start = None
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {'start', 'end', 'text'} or not isinstance(edit['text'], str):
            raise ValueError('Each edit requires start, end, and text.')
        points = []
        for key in ('start', 'end'):
            point = edit[key]
            if not isinstance(point, dict) or set(point) != {'line', 'column'} or any(
                    type(point[k]) is not int or point[k] < 1 for k in ('line', 'column')):
                raise ValueError('Positions require positive one-based line and Unicode character column.')
            points.append((point['line'], point['column']))
        if points[1] < points[0] or (previous is not None and
                (points[0] < previous or points[0] == previous_start)):
            raise ValueError('Edits must be ordered and non-overlapping, with distinct insertion points.')
        previous_start, previous = points
    return edits


EDITOR_ID = 'editor'  # the single Editor's Micro session (project_workspace.EDITOR_ID)
FOLLOWUP = ('view', 'status', 'reload', 'read', 'apply', 'save')


def select(records, project, session, action, files, args):
    """Choose the Micro for a request.

    Opens go to the single Editor. A live per-project Editor still serves an
    explicit --session, Reader navigation into a project it holds, and buffer
    actions on a file that only it has open.
    """
    single = [r for r in records if r['session'] == EDITOR_ID]
    legacy = [r for r in records if r['session'] != EDITOR_ID and r['project'] == project]
    if args.new:
        return [r for r in legacy if not session or r['session'] == session]
    # Only an inherited workspace ID is a hint. Exact targeting takes precedence
    # even when another editor is the sole holder of the requested file.
    if getattr(args, 'session', None) is not None:
        named = [r for r in single + legacy if r['session'] == args.session]
        if not named:
            raise ValueError('The requested Editor session is unavailable. Check workspace-edit list.')
        return named
    if session and session != EDITOR_ID:
        named = [r for r in legacy if r['session'] == session]
        if named:
            return named
    if action in FOLLOWUP + ('reload-ui',) or args.navigation or args.if_open:
        if files and single and legacy:
            holders = [r for r in single + legacy if str(files[0]) in r.get('files', ())]
            if len(holders) == 1:
                return holders
        return single or legacy
    return single


def show_project(root, start=False, session=None):
    """Bring a project forward in the Editor without activating its window (design §3)."""
    from project_workspace import activate, editor_record
    if session is not None and (session != EDITOR_ID or start):
        raise ValueError('show-project targets the single Editor. Omit --session to allow --start.')
    record = editor_record()
    if record is None:
        if session is not None:
            raise ValueError('The requested Editor session is unavailable. Check workspace-edit list.')
        if not start:
            print(json.dumps({'ok': True, 'skipped': 'not_running'}))
            return 0
        from project_open import run as launch
        return launch(['--terminal', str(root), '--no-post-open'])
    micro = next((r for r in live() if r['session'] == EDITOR_ID), None)
    if micro is None:
        raise ValueError('The Editor control interface is not ready.')
    send(micro, str(root), action='show-project')
    print(json.dumps({'ok': True, 'project': str(root), 'shell': activate(record, root)}))
    return 0


def reveal_single(micro, *, focus):
    from project_workspace import editor_record, remote
    record = editor_record()
    pane = micro.get('kitty_window', '')
    if record is None or not pane.isdecimal():
        raise ValueError('Cannot identify the Editor window.')
    if focus:
        remote(record, 'focus-window', '--match', 'id:' + pane)
    else:
        remote(record, 'kitten', '--match', 'id:' + pane, str(Path(__file__).with_name('kitty_reveal.py')))
    from desktop_launch import desktop, single_window
    from project_open import remembered_window
    window = remembered_window(single_window('Editor', remembered_window()))
    if not desktop('reveal', '--window', window).get('ok'):
        raise ValueError('The desktop could not reveal the Editor window.')
    if focus and not desktop('focus', '--window', window).get('ok'):
        raise ValueError('The desktop could not activate the Editor window.')


def run(argv=None, _locked=False):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', nargs='*', help='folder or files; list inspects live editors; show-project ROOT brings a project forward in the Editor without activating its window')
    parser.add_argument('--project', help='project root')
    parser.add_argument('--session', help='require this exact Editor session ID')
    parser.add_argument('--line', type=int, default=0, help='one-based cursor line; omit to preserve it')
    parser.add_argument('--column', type=int, default=1)
    parser.add_argument('--select-end-line', type=int, default=0, help='exclusive end of source selection')
    parser.add_argument('--select-end-column', type=int, default=0)
    parser.add_argument('--navigation', action='store_true', help='expire interactive navigation after 700 ms')
    parser.add_argument('--end-line', type=int, default=0, help='inclusive end of the highlighted range')
    parser.add_argument('--top-line', type=int, default=0, help='one-based first visible buffer line')
    parser.add_argument('--highlight', action='store_true', help='temporary display-only line highlight')
    parser.add_argument('--if-open', action='store_true', help='skip rather than open a new buffer/window')
    parser.add_argument('--if-clean', action='store_true', help='skip navigation for an unsaved buffer')
    parser.add_argument('--focus', action='store_true', help='also reveal the managed Kitty editor pane')
    parser.add_argument('--reveal', action='store_true', help='show the editor terminal tab without raising its desktop window')
    parser.add_argument('--discard', action='store_true', help='reload: explicitly discard the inspected buffer edits')
    parser.add_argument('--expected-version', default='', help='reload/apply/save: complete buffer SHA256 returned by status/read')
    parser.add_argument('--edits-file', help='apply: JSON array of start/end/text edits; - reads stdin')
    parser.add_argument('--new', action='store_true', help='open a separate per-project editor window')
    parser.add_argument('--start', action='store_true', help='show-project: start the Editor when it is not running')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--register', type=int, metavar='PID', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.register:
        register(args.register, args.project or os.environ.get('PROJECT_WORKSPACE_ROOT') or str(Path.cwd()),
                 args.session or os.environ.get('PROJECT_WORKSPACE_ID', ''))
        return 0
    if bool(args.select_end_line) != bool(args.select_end_column) or (args.select_end_line and
            (args.line < 1 or args.column < 1 or (args.select_end_line, args.select_end_column) <= (args.line, args.column))):
        parser.error('Source selection requires an exclusive end after the starting line/column.')
    if args.expected_version and (len(args.expected_version) != 64 or any(c not in 'abcdef0123456789' for c in args.expected_version)):
        parser.error('--expected-version must be the SHA256 returned by status.')
    action = 'open'
    if args.paths and args.paths[0] in ('view', 'status', 'reload', 'reload-ui', 'read', 'apply', 'save', 'show-project'):
        action = args.paths.pop(0)
    if action == 'show-project':
        if len(args.paths) != 1 or not Path(args.paths[0]).expanduser().is_dir():
            parser.error('show-project requires one project directory.')
        return show_project(Path(args.paths[0]).expanduser().resolve(), start=args.start, session=args.session)
    if args.discard and action != 'reload':
        parser.error('--discard applies only to reload.')
    if args.expected_version and action not in ('reload', 'apply', 'save'):
        parser.error('--expected-version applies only to reload/apply/save.')
    if (args.edits_file is not None) != (action == 'apply') or (action == 'apply' and not args.expected_version):
        parser.error('apply requires --edits-file and --expected-version; --edits-file applies only to apply.')
    if action == 'save' and not args.expected_version:
        parser.error('save requires --expected-version from a fresh status/read.')
    edits = load_edits(args.edits_file) if action == 'apply' else None
    if action == 'reload-ui' and args.paths:
        parser.error('reload-ui takes no document path.')
    if action in ('reload', 'view', 'read', 'apply', 'save') and len(args.paths) != 1:
        parser.error(f'{action} requires exactly one file.')
    if args.paths == ['list']:
        records = live()
        print(json.dumps(records, indent=2) if args.json else '\n'.join(
            f'{r["session"]}  {r["project"]}  {r.get("path", "")}' for r in records))
        return 0
    files = [Path(p).expanduser().resolve() for p in args.paths]
    folder = files.pop(0) if files and files[0].is_dir() else None
    if any(path.is_dir() for path in files):
        parser.error('Pass at most one folder, followed by file paths.')
    project = args.project or (str(folder) if folder else os.environ.get('PROJECT_WORKSPACE_ROOT'))
    if not project and files:
        from project_workspace import project_root
        project = project_root(files[0]) or str(files[0].parent)
    project = str(Path(project or '.').expanduser().resolve())
    session = args.session or os.environ.get('PROJECT_WORKSPACE_ID')
    identity = hashlib.sha256((project + '\0' + str(session or '')).encode()).hexdigest()
    guard = contextlib.nullcontext() if _locked else (runtime() / ('launch-' + identity + '.lock')).open('a')
    with guard as lock:
        if not _locked:
            fcntl.flock(lock, fcntl.LOCK_EX)
        records = live()
        matches = select(records, project, session, action, files, args)
        if len(matches) > 1 and not args.new:
            raise ValueError('Multiple editors match; select --session from workspace-edit list.')
        if matches and not args.new:
            if action in ('read', 'apply', 'save') and matches[0].get('protocol', 1) < 3:
                raise ValueError('Reload Editor UI or reopen it to enable live-buffer read/apply; current buffers are untouched.')
            if action == 'save' and not matches[0].get('save_controls'):
                raise ValueError('Reload Editor UI to enable version-checked saves; current buffers are untouched.')
            modern = action != 'open' or args.if_open or args.if_clean or args.highlight or args.top_line or args.end_line
            if modern and matches[0].get('protocol', 1) < 2:
                if args.if_open:
                    if args.json: print(json.dumps({'ok': True, 'skipped': 'editor_needs_restart'}))
                    return 0
                raise ValueError('Reopen Editor to enable the updated view/status controls; its current buffers are untouched.')
            if (args.navigation or args.select_end_line or args.select_end_column) and matches[0].get('protocol', 1) < 4:
                raise ValueError('Reopen Editor to enable safe navigation and source selections; buffers are untouched.')
            result = {'ok': True}
            for path in files or ([None] if action in ('status', 'reload-ui') else []):
                extra = {'edits': edits} if action == 'apply' else {}
                result = send(matches[0], path, max(0, args.line), max(1, args.column),
                              action=action, end_line=args.end_line, top_line=args.top_line,
                              highlight=args.highlight, if_open=args.if_open, if_clean=args.if_clean,
                              discard=args.discard, expected_version=args.expected_version,
                              select_end_line=args.select_end_line, select_end_column=args.select_end_column,
                              navigation=args.navigation, **extra)
            present = (args.focus or args.reveal) and not result.get('skipped')
            if matches[0]['session'] == EDITOR_ID:
                if action == 'open' and not args.navigation and not result.get('skipped'):
                    from project_workspace import activate, editor_record, project_root
                    root = project_root(files[-1]) if files else project
                    if not files:
                        result = send(matches[0], root, action='show-project')
                    record = editor_record()
                    if record is not None and root:
                        activate(record, root)
                if present:
                    reveal_single(matches[0], focus=args.focus)
            elif present:
                from project_workspace import live_workspaces as workspaces, remote
                selected = [r for r in workspaces(session=matches[0]['session'], inspect_tabs=False) if r['id'] == matches[0]['session']]
                pane = matches[0].get('kitty_window', '')
                if len(selected) == 1 and pane.isdecimal():
                    if args.focus:
                        remote(selected[0], 'focus-window', '--match', 'id:' + pane)
                    else:
                        remote(selected[0], 'kitten', '--match', 'id:' + pane,
                               str(Path(__file__).with_name('kitty_reveal.py')))
                else:
                    result['focus_unavailable'] = True
                if args.focus:
                    from desktop_launch import desktop
                    if result.get('focus_unavailable'):
                        raise ValueError('Cannot identify the Editor window to focus.')
                    desktop('focus', '--app-id', 'workspace-editor',
                            '--title-prefix', 'Editor — ' + selected[0]['name'])
                if args.reveal:
                    from desktop_launch import reveal_existing
                    if result.get('focus_unavailable'):
                        raise ValueError('Editor opened the location, but its desktop window could not be identified.')
                    reveal_existing('workspace-editor', 'Editor — ' + selected[0]['name'])
            if args.json or action in ('status', 'reload', 'reload-ui', 'read', 'apply', 'save'):
                print(json.dumps(dict(matches[0], **result)))
            return 0
        if args.if_open:
            if args.json: print(json.dumps({'ok': True, 'skipped': 'not_open'}))
            return 0
        if action in ('status', 'reload', 'reload-ui', 'view', 'read', 'apply', 'save'):
            raise ValueError('No live editor matches. Use workspace-edit list and select --project/--session.')
        from project_open import run as launch
        session = (session or secrets.token_hex(8)) if args.new else EDITOR_ID
        command = ['--terminal', project]
        if args.new:
            command.append('--new')
        if args.focus:
            command.append('--focus')
        if args.new:
            command += ['--session', session]
        command += ['--line', str(max(1, args.line)), '--column', str(max(1, args.column))]
        for path in files:
            command += ['--file', str(path)]
        result = launch(command)
        if result or not (args.highlight or args.top_line or args.focus or args.reveal or args.json):
            return result
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if any(r['session'] == session and (session == EDITOR_ID or r['project'] == project) for r in live()):
                followup = ['--project', project, '--session', session, '--line', str(args.line),
                            '--column', str(args.column), '--end-line', str(args.end_line), '--top-line', str(args.top_line)]
                for flag, enabled in [('--highlight', args.highlight), ('--focus', args.focus), ('--reveal', args.reveal), ('--json', args.json)]:
                    if enabled: followup.append(flag)
                return run([*followup, *map(str, files)], _locked=True)
            time.sleep(.08)
        raise ValueError('Editor launched; its updated control interface is not yet available.')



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
        sys.exit(ui.main(reraise, 'workspace-edit'))
