"""People's view of the `paper` shell workflow; agents and pipes never reach it.

`paper` calls this only when cli_ui.human() holds, so its plain output stays as is:
    paper_ui.py step --label LABEL [--git] [--rerun CMD] -- COMMAND ...
    paper_ui.py overleaf-refresh
    paper_ui.py status --base BRANCH --execution local|cloud
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cli_ui import Live, duration, ui  # noqa: E402

# Git asks for credentials on the terminal; behind a spinner it is told not to.
PROMPT_MARKERS = ('terminal prompts disabled', 'could not read Username', 'could not read Password')


def git(*args):
    result = subprocess.run(['git', *args], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def hint(text):
    ui.say(f'  {ui.dim("hint:")} {text}')


def step(label, command, interactive_git=False, rerun=None):
    """Run COMMAND behind a spinner; on failure show its tail and the next command."""
    child = dict(os.environ, WORKSPACE_UI='plain')
    quiet = dict(child, GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never') if interactive_git else child
    result = ui.run(command, label, check=False, env=quiet)
    if not result.returncode:
        return 0
    if interactive_git and any(marker in result.stdout for marker in PROMPT_MARKERS):
        # Nothing ran past the refused prompt: repeat the step on the real terminal.
        ui.warn('Git needs your credentials; continuing in the terminal.')
        started = time.monotonic()
        code = subprocess.run(command, env=child).returncode
        if not code:
            ui.ok(f'{label}  {ui.dim(duration(time.monotonic() - started))}')
        return code
    git_dir = git('rev-parse', '--git-dir')
    if git_dir and (Path(git_dir) / 'MERGE_HEAD').exists():
        hint('fix the conflicted files, then: git add FILES && git merge --continue'
             + (f' && {rerun}' if rerun else '') + '  (abandon with git merge --abort)')
    elif '[rejected]' in result.stdout and rerun == 'paper publish':
        hint('the remote changed meanwhile; paper publish again merges it first')
    elif '[rejected]' in result.stdout and rerun == 'paper backup':
        hint('GitHub has newer commits; merge them first (paper sync on the base branch)')
    return result.returncode


def overleaf_refresh():
    """`overleaf_build refresh --install` for people: a spinner, never a JSON dump."""
    import overleaf_build
    if os.environ.get('GITHUB_ACTIONS') == 'true' or not overleaf_build.project_id():
        return 0  # Nothing to verify; the plain command prints only {}.
    command = [sys.executable, str(Path(overleaf_build.__file__).resolve()), 'refresh', '--install']
    live = Live(ui, 'Check the Overleaf build environment').start()
    try:
        result = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    except BaseException:
        live.stop('stop')
        raise
    if not result.returncode:
        live.stop('ok')
        return 0
    try:
        warning = json.loads(result.stdout).get('warning', '')
    except ValueError:
        warning = ''
    live.stop('stop', 'Overleaf build check unavailable')
    ui.warn((warning or 'Overleaf verification is unavailable.').rstrip()
            + ' Local builds remain usable.')
    return 0


# ── paper status ────────────────────────────────────────────────────────────
def ago(seconds):
    if seconds < 60:
        return 'just now'
    for size, unit in ((86400, 'day'), (3600, 'hour'), (60, 'min')):
        if seconds >= size:
            count = int(seconds // size)
            return f'{count} {unit}{"s" if count != 1 and unit != "min" else ""} ago'


def plural(count, word):
    return f'{count} {word}{"" if count == 1 else "s"}'


def exists(ref):
    return git('rev-parse', '--verify', '--quiet', ref + '^{commit}') is not None


def counts(left, right):
    """(commits only in left, commits only in right)."""
    value = git('rev-list', '--left-right', '--count', f'{left}...{right}')
    return tuple(map(int, value.split())) if value else (0, 0)


def manuscript(ref):
    import overleaf_content
    policy = overleaf_content.exclusions()
    return {e.split(b'\t', 1)[1]: e.split(b'\t', 1)[0]
            for e in overleaf_content.entries(ref) if not overleaf_content.excluded(e, policy)}


def github_rows(name, base, current, prefix):
    if not exists(f'refs/remotes/github/{name}'):
        return [('warn', f'{name} is not on GitHub yet', 'paper backup' if current else None)]
    mine, theirs = counts(name, f'refs/remotes/github/{name}')
    rows = []
    if mine:
        rows.append(('warn', f'{prefix}{plural(mine, "commit")} not backed up',
                     'paper backup' if current else None))
    if theirs:
        rows.append(('warn', f'{prefix}{plural(theirs, "new commit")} on GitHub',
                     'paper sync' if current and name == base else None))
    return rows or [('ok', f'{name} backed up', None)]


def overleaf_rows(base):
    remote = f'refs/remotes/overleaf/{base}'
    if not exists(remote):
        return [(None, 'not fetched yet', 'paper sync')]
    try:
        if manuscript(base) == manuscript(remote):
            return [('ok', 'manuscript synchronized', None)]
        rows = []
        source, imported = f'refs/paper-sync/{base}/source', f'refs/paper-sync/{base}/overleaf'
        if exists(imported) and git('merge-base', '--is-ancestor', imported, remote) is not None:
            new = counts(remote, imported)[0]
            if new:
                rows.append(('warn', f'{plural(new, "Overleaf commit")} to import', 'paper sync'))
        if exists(source) and manuscript(base) != manuscript(source):
            rows.append(('warn', f'{base} has unpublished manuscript changes', 'paper publish'))
        return rows or [('warn', 'manuscript differs', 'paper sync, then paper publish')]
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        return [('fail', f'cannot compare the manuscript: {error}', 'paper doctor')]


def status(base, execution):
    root = Path.cwd()
    try:
        config = json.loads(Path('.paper/config.json').read_text())
    except (OSError, ValueError):
        config = {}
    title = str(config.get('project_name') or root.name)
    where = str(root).replace(str(Path.home()), '~', 1)
    branch = git('symbolic-ref', '--quiet', '--short', 'HEAD')
    rows = []
    if branch is None:
        rows.append(('Branch', 'fail', 'detached HEAD', f'git switch {base}'))
    elif branch == base:
        rows.append(('Branch', '', f'{branch} {ui.dim("(base)")}', None))
    else:
        ahead = counts(branch, base)[0]
        rows.append(('Branch', '', f'{branch} {ui.dim("· " + plural(ahead, "commit") + " not in " + base)}',
                     'paper publish' if ahead else None))

    others = [name for name in (git('for-each-ref', '--format=%(refname:short)', 'refs/heads/') or '').splitlines()
              if name and name not in (base, branch)]
    if others:
        listed = ', '.join(others[:6]) + (f' and {len(others) - 6} more' if len(others) > 6 else '')
        rows.append(('', 'detail', f'also {listed}', None))

    git_dir = Path(git('rev-parse', '--git-dir') or '.git')
    operation = next((name for name, marker in (('merge', 'MERGE_HEAD'), ('rebase', 'rebase-merge'),
                                                ('rebase', 'rebase-apply'), ('cherry-pick', 'CHERRY_PICK_HEAD'),
                                                ('revert', 'REVERT_HEAD'))
                      if (git_dir / marker).exists()), None)
    listing = subprocess.run(['git', 'status', '--short'], capture_output=True, text=True).stdout
    changes = [line for line in listing.splitlines() if line]
    if operation:
        rows.append(('Changes', 'fail', f'{operation} in progress', 'git status'))
    elif changes:
        rows.append(('Changes', 'warn', plural(len(changes), 'uncommitted change'), 'paper commit "message"'))
    else:
        rows.append(('Changes', 'ok', 'clean', None))
    shown = changes[:6] + ([f'… and {len(changes) - 6} more'] if len(changes) > 6 else [])
    rows += [('', 'detail', line, None) for line in shown]

    names = [base] if branch in (None, base) else [branch, base]
    backups = [row for name in names
               for row in github_rows(name, base, name == branch, f'{name}: ' if len(names) > 1 else '')]
    rows += [('GitHub' if index == 0 else '', *row) for index, row in enumerate(backups)]

    if execution == 'cloud':
        rows.append(('Overleaf', None, 'published by GitHub Actions (cloud mode)', None))
    else:
        for index, (mark, text, command) in enumerate(overleaf_rows(base)):
            rows.append(('Overleaf' if index == 0 else '', mark, text, command))


    if operation:  # Nothing else runs until it is finished: keep only its own next step.
        rows = [(label, mark, text, command if label == 'Changes' else None)
                for label, mark, text, command in rows]
    marks = {'ok': ui.green('✓'), 'warn': ui.yellow('!'), 'fail': ui.red('✗'), None: ui.dim('·'), '': ''}
    lines = [f'{ui.bold(title)}  {ui.dim(where)}']
    for label, mark, text, command in rows:
        if mark == 'detail':
            lines.append(f'  {"":<9} {ui.dim(text)}')
            continue
        suffix = f'  {ui.dim("→")} {command}' if command else ''
        lines.append(f'  {label:<9} {marks[mark] + " " if mark != "" else ""}{text}{suffix}')
    fetched = Path(git('rev-parse', '--git-common-dir') or git_dir) / 'FETCH_HEAD'
    if fetched.exists():
        lines.append(ui.dim(f'  Remote state from the last fetch, {ago(time.time() - fetched.stat().st_mtime)}.'))
    else:
        lines.append(ui.dim('  Remote state was never fetched; paper sync fetches it.'))
    print('\n'.join(lines))
    return 0


def main(argv):
    parser = argparse.ArgumentParser(prog='paper_ui.py')
    sub = parser.add_subparsers(dest='action', required=True)
    run = sub.add_parser('step')
    run.add_argument('--label', required=True)
    run.add_argument('--git', action='store_true', help='retry on the terminal when Git needs credentials')
    run.add_argument('--rerun', help='the paper command to repeat after fixing a failure')
    run.add_argument('command', nargs=argparse.REMAINDER)
    sub.add_parser('overleaf-refresh')
    show = sub.add_parser('status')
    show.add_argument('--base', required=True)
    show.add_argument('--execution', default='local')
    args = parser.parse_args(argv)
    if args.action == 'step':
        command = args.command[1:] if args.command[:1] == ['--'] else args.command
        return step(args.label, command, args.git, args.rerun)
    if args.action == 'overleaf-refresh':
        return overleaf_refresh()
    return status(args.base, args.execution)


if __name__ == '__main__':
    sys.exit(ui.main(main, 'paper', sys.argv[1:]))
