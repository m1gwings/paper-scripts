#!/usr/bin/env python3
"""Shared terminal experience for our command-line tools (stdlib only, one file).

Canonical copy: agents-config/terminal/cli_ui.py. Other repositories vendor this file
unchanged (same CLI_UI_VERSION); update every copy together via cross-project-change.

Contract
- Two audiences. A person at a terminal gets live spinners, progress bars, colour,
  collapsed subprocess noise and readable errors. Agents and pipes get exactly the
  plain, concise output the tool printed before: everything decorative is skipped.
  Human mode needs stderr on a TTY and no agent marker in the environment;
  WORKSPACE_UI=plain|human overrides the detection, NO_COLOR drops colour.
- Results go to stdout, unchanged in both modes. Progress, warnings and errors go
  to stderr.
- Expected failures raise Fail(message, hint) and print `tool: message` plus an
  optional `hint:` line, never a traceback. Unexpected exceptions print one line and
  save the traceback to ~/.cache/workspace-cli/ (printed in full with --debug or
  WORKSPACE_DEBUG=1). Ctrl-C exits 130 with "Interrupted.".

Python
    from cli_ui import ui, Fail
    with ui.step('Back up main to GitHub'): ...
    ui.run(['git', 'push'], 'Back up main to GitHub')
    for item in ui.progress(items, 'Uploading', unit='file'): ...
    raise Fail('No Overleaf remote.', hint='paper doctor')
    sys.exit(ui.main(main, 'paper'))            # wraps the entry point

Shell (for bash tools)
    python3 cli_ui.py run --label 'Back up main to GitHub' -- git push github main
    python3 cli_ui.py fail 'Working tree is not clean.' --hint 'paper commit "msg"' --prog paper
    python3 cli_ui.py suggest publihs publish sync status   # prints the closest name
"""
import argparse
import atexit
import collections
import contextlib
import datetime
import difflib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback

CLI_UI_VERSION = 1
AGENT_MARKERS = ('AI_AGENT', 'CLAUDECODE', 'CODEX_SANDBOX', 'CODEX_THREAD_ID', 'CODEX_WORKSPACE_ID',
                 'AGENTS_WORKSPACE_PROVIDER', 'GEMINI_CLI', 'ANTIGRAVITY_AGENT', 'CI')
SPINNER = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'
BLOCKS = ' ▏▎▍▌▋▊▉█'
LOG_DIR = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'workspace-cli'


class Fail(Exception):
    """An expected failure: printed as `prog: message` (+ hint), exit status `code`."""

    def __init__(self, message, hint=None, code=1, details=None):
        super().__init__(message)
        self.message, self.hint, self.code, self.details = message, hint, code, details


def human(stream=None, environ=None):
    """True when a person reads `stream` (stderr by default): TTY and no agent marker."""
    environ = os.environ if environ is None else environ
    forced = environ.get('WORKSPACE_UI', '').lower()
    if forced in ('plain', 'human'):
        return forced == 'human'
    if environ.get('TERM') == 'dumb' or any(environ.get(name) for name in AGENT_MARKERS):
        return False
    stream = sys.stderr if stream is None else stream
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


def duration(seconds):
    if seconds < 10:
        return f'{seconds:.1f}s'
    seconds = int(round(seconds))
    if seconds < 3600:
        return f'{seconds // 60}:{seconds % 60:02d}' if seconds >= 60 else f'{seconds}s'
    return f'{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}'


def size(value, unit='B'):
    if unit != 'B':
        return f'{value:,.0f}' if float(value).is_integer() else f'{value:,.1f}'
    for prefix in ('', 'k', 'M', 'G', 'T'):
        if abs(value) < 1000 or prefix == 'T':
            return f'{value:.0f} {prefix}B' if not prefix else f'{value:.1f} {prefix}B'
        value /= 1000


ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')


def clip(text, width):
    """Cut `text` to `width` visible cells, keeping colour codes intact (and reset)."""
    out, seen, pos = [], 0, 0
    for match in ANSI.finditer(text):
        chunk = text[pos:match.start()]
        if seen + len(chunk) > width:
            out.append(chunk[:max(width - seen - 1, 0)] + '…')
            return ''.join(out) + '\x1b[0m'
        out.append(chunk + match.group())
        seen += len(chunk)
        pos = match.end()
    chunk = text[pos:]
    if seen + len(chunk) > width:
        return ''.join(out) + chunk[:max(width - seen - 1, 0)] + '…' + ('\x1b[0m' if out else '')
    return ''.join(out) + chunk


def bar(fraction, width):
    fraction = min(max(fraction, 0.0), 1.0)
    cells = fraction * width
    full = int(cells)
    part = BLOCKS[int((cells - full) * 8)] if full < width else ''
    return ('█' * full + part).ljust(width)


class UI:
    def __init__(self, stream=None, environ=None):
        self.stream = sys.stderr if stream is None else stream
        self.environ = os.environ if environ is None else environ
        self.human = human(self.stream, self.environ)
        self.color = self.human and not self.environ.get('NO_COLOR')
        self.prog = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else 'tool'
        self._live = None
        self._lock = threading.RLock()
        self._cursor_hidden = False

    # ── styling ────────────────────────────────────────────────────────────
    def style(self, text, code):
        return f'\033[{code}m{text}\033[0m' if self.color else text

    def green(self, text): return self.style(text, '32')
    def red(self, text): return self.style(text, '31')
    def yellow(self, text): return self.style(text, '33')
    def bold(self, text): return self.style(text, '1')
    def dim(self, text): return self.style(text, '2')

    def readable(self):
        """Formatted tables for people: human mode and stdout on the terminal too, so a
        pipe (`| grep`) keeps the plain format. WORKSPACE_UI=human forces it."""
        if not self.human:
            return False
        if self.environ.get('WORKSPACE_UI', '').lower() == 'human':
            return True
        try:
            return sys.stdout.isatty()
        except (AttributeError, ValueError):
            return False

    def width(self):
        return max(20, shutil.get_terminal_size((100, 24)).columns)

    # ── plain messages (stderr) ────────────────────────────────────────────
    def _emit(self, line):
        with self._lock:
            live = self._live
            if live:
                live._clear()
            print(line, file=self.stream, flush=True)
            if live:
                live._draw()

    def out(self, text):
        """A result line on stdout that does not collide with a live spinner or bar."""
        with self._lock:
            live = self._live
            if live and self.stream.isatty():
                live._clear()
                self.stream.flush()
            print(text, flush=True)
            if live:
                live._draw()

    def say(self, text):
        """A line for both audiences on stderr."""
        self._emit(text)

    def note(self, text):
        """A line only people see (hints, summaries an agent does not need)."""
        if self.human:
            self._emit(self.dim(text))

    def ok(self, text):
        self._emit(f'{self.green("✓")} {text}' if self.human else text)

    def warn(self, text):
        self._emit(f'{self.yellow("!")} {text}' if self.human else f'{self.prog}: warning: {text}')

    def error(self, message, hint=None):
        if self.human:
            self._emit(f'{self.red("✗")} {self.bold(message)}')
            if hint:
                self._emit(f'  {self.dim("hint:")} {hint}')
        else:
            self._emit(f'{self.prog}: {message}')
            if hint:
                self._emit(f'hint: {hint}')

    # ── live line ──────────────────────────────────────────────────────────
    def _hide_cursor(self):
        if not self._cursor_hidden:
            self.stream.write('\033[?25l')
            self._cursor_hidden = True
            atexit.register(self._show_cursor)

    def _show_cursor(self):
        if self._cursor_hidden:
            try:
                self.stream.write('\033[?25h')
                self.stream.flush()
            except (OSError, ValueError):
                pass
            self._cursor_hidden = False

    @contextlib.contextmanager
    def step(self, label, plain=False, done=None, transient=False):
        """Spinner with elapsed time while the block runs, then ✓/✗ with its duration.

        Non-human mode prints `label` once when plain=True, otherwise nothing.
        `done` replaces the label on the ✓ line; inside the block, set live.done to
        decide it from the outcome, or live.failed = True to end with ✗ without raising. transient=True erases the line on success (quick
        lookups). Yields the Live object: call .update(detail) to show a dim detail."""
        if not self.human:
            if plain:
                self._emit(label)
            yield _NullLive()
            return
        live = Live(self, label)
        live.done, live.transient = done, transient
        live.start()
        try:
            yield live
        except BaseException as error:
            live.transient = False
            live.stop('fail' if not isinstance(error, (KeyboardInterrupt, GeneratorExit)) else 'stop')
            raise
        live.stop('fail' if live.failed else 'ok', live.done)

    def run(self, command, label=None, plain=False, check=True, tail=20, hint=None, **kwargs):
        """Run a command. People see a spinner with its latest output line and, on
        failure, the last `tail` lines; non-human mode passes output through as
        before (printing `label` first when plain=True). Returns CompletedProcess
        (stdout captured only in human mode). check=True raises Fail on non-zero."""
        label = label or ' '.join(map(str, command))
        if not self.human:
            if plain:
                self._emit(label)
            result = subprocess.run(command, **kwargs)
            if check and result.returncode:
                raise Fail(f'{label} failed (exit {result.returncode}).', hint=hint, code=result.returncode)
            return result
        lines = collections.deque(maxlen=max(tail, 1))
        live = Live(self, label).start()
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       stdin=kwargs.pop('stdin', subprocess.DEVNULL), **kwargs)
            buffer = b''
            while True:
                chunk = process.stdout.read1(4096)
                if not chunk:
                    break
                buffer += chunk
                parts = buffer.replace(b'\r', b'\n').split(b'\n')
                buffer = parts.pop()
                for part in parts:
                    text = part.decode(errors='replace').strip()
                    if text:
                        lines.append(text)
                        live.update(text)
            if buffer.strip():
                lines.append(buffer.decode(errors='replace').strip())
            code = process.wait()
            process.stdout.close()
        except BaseException as error:
            live.stop('stop' if isinstance(error, KeyboardInterrupt) else 'fail')
            if not isinstance(error, KeyboardInterrupt) and isinstance(error, OSError):
                raise Fail(f'{label}: cannot run {command[0]} ({error.strerror or error}).', hint=hint) from error
            raise
        if code:
            live.fail_detail = list(lines)
        live.stop('fail' if code else 'ok')
        if code and check:
            raise Fail(f'{label} failed (exit {code}).', hint=hint, code=code)
        return subprocess.CompletedProcess(command, code, '\n'.join(lines), None)

    def progress(self, iterable=None, label='', total=None, unit='item', plain=False, initial=0):
        """tqdm-like bar for people; returns the iterable untouched for agents (printing
        `label` once when plain=True). Without an iterable, returns a Progress to .update().
        `initial` counts work already done before now (shown, but not in rate/ETA)."""
        if total is None and iterable is not None:
            try:
                total = len(iterable)
            except TypeError:
                total = None
        if not self.human:
            if plain:
                self._emit(label)
            return iter(iterable) if iterable is not None else _NullProgress()
        progress = Progress(self, label, total, unit, initial)
        return progress.wrap(iterable) if iterable is not None else progress

    def watch(self, render, interval=2.0, until=None, plain_once=True, detach=None):
        """Redraw `render()` (a list of lines) in place every `interval` seconds until
        `until(lines)` is true. Non-human mode prints it once (plain_once). With
        `detach` (e.g. the command that reattaches), Ctrl-C stops watching, prints it
        and returns None instead of raising KeyboardInterrupt."""
        if not self.human:
            lines = render()
            if plain_once:
                print('\n'.join(lines), flush=True)
            return lines
        drawn = 0
        self._hide_cursor()
        try:
            while True:
                lines = render()
                width = self.width()
                text = ''.join(f'\033[2K{clip(line, width - 1)}\n' for line in lines)
                sys.stdout.write((f'\033[{drawn}F' if drawn else '') + text +
                                 ('\033[J' if len(lines) < drawn else ''))
                sys.stdout.flush()
                drawn = len(lines)
                if until and until(lines):
                    return lines
                time.sleep(interval)
        except KeyboardInterrupt:
            if detach is None:
                raise
            self._show_cursor()
            self._emit(f'\n{self.dim("Stopped watching; it keeps running. Reattach:")} {detach}')
            return None
        finally:
            self._show_cursor()

    # ── entry point ────────────────────────────────────────────────────────
    def main(self, function, prog=None, argv=None):
        """Call function(argv) (or function() when argv is None) and turn failures
        into readable messages and exit codes. Use as sys.exit(ui.main(main))."""
        if prog:
            self.prog = prog
        debug = bool(self.environ.get('WORKSPACE_DEBUG'))
        if argv is not None and '--debug' in argv:
            argv = [arg for arg in argv if arg != '--debug']
            debug = True
        try:
            result = function(argv) if argv is not None else function()
            return 0 if result is None else result
        except Fail as failure:
            if failure.details:
                for line in failure.details:
                    self._emit(self.dim(f'  │ {line}') if self.human else line)
            self.error(failure.message, failure.hint)
            return failure.code
        except KeyboardInterrupt:
            self._emit('\nInterrupted.' if self.human else f'{self.prog}: interrupted')
            return 130
        except BrokenPipeError:  # `| head` closed stdout: stop quietly, without a shutdown warning
            with contextlib.suppress(OSError, ValueError, AttributeError):
                os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
            return 0
        except SystemExit:
            raise
        except Exception as error:  # unexpected: short message, full traceback saved
            if debug:
                traceback.print_exc()
                return 1
            log = save_traceback(self.prog)
            message = f'unexpected {type(error).__name__}: {error}'.strip().rstrip(':')
            self.error(message, hint=f'details in {log}' if log else 'rerun with --debug for the traceback')
            return 1
        finally:
            self._show_cursor()


def save_traceback(prog):
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        path = LOG_DIR / f'{prog}-{stamp}.log'
        path.write_text(f'{" ".join(sys.argv)}\n\n{traceback.format_exc()}')
        logs = sorted(LOG_DIR.glob(f'{prog}-*.log'))
        for old in logs[:-20]:
            old.unlink(missing_ok=True)
        return str(path).replace(str(Path.home()), '~', 1)
    except OSError:
        return None


class _NullLive:
    fail_detail = None

    def update(self, detail=''):
        pass


class _NullProgress:
    def update(self, amount=1, detail=None):
        pass

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class Live:
    """One self-redrawing status line on stderr (spinner, label, detail, elapsed)."""

    def __init__(self, ui, label):
        self.ui, self.label, self.detail = ui, label, ''
        self.start_time = time.monotonic()
        self.fail_detail = None
        self.done = None
        self.transient = False
        self.failed = False
        self._stop = threading.Event()
        self._thread = None
        self._frame = 0

    def start(self):
        with self.ui._lock:
            self.ui._live = self
            self.ui._hide_cursor()
        self._thread = threading.Thread(target=self._spin, daemon=True)
        self._thread.start()
        return self

    def update(self, detail=''):
        self.detail = detail
        self._draw()

    def _spin(self):
        while not self._stop.wait(0.1):
            self._frame += 1
            self._draw()

    def line(self):
        elapsed = duration(time.monotonic() - self.start_time)
        head = f'{SPINNER[self._frame % len(SPINNER)]} {self.label}'
        room = self.ui.width() - len(head) - len(elapsed) - 4
        detail = self.detail
        if detail and room > 8:
            detail = detail if len(detail) <= room else detail[:room - 1] + '…'
            return f'{self.ui.style(head[0], "36")}{head[1:]}  {self.ui.dim(detail)}  {self.ui.dim(elapsed)}'
        head = head if len(head) <= self.ui.width() - len(elapsed) - 3 else head[:self.ui.width() - len(elapsed) - 4] + '…'
        return f'{self.ui.style(head[0], "36")}{head[1:]}  {self.ui.dim(elapsed)}'

    def _clear(self):
        self.ui.stream.write('\r\033[2K')

    def _draw(self):
        with self.ui._lock:
            if self.ui._live is self:
                self.ui.stream.write('\r\033[2K' + self.line())
                self.ui.stream.flush()

    def stop(self, outcome, done=None):
        """End the line as 'ok' ✓, 'fail' ✗, 'warn' !, or 'stop' ■."""
        self._stop.set()
        if self._thread:
            self._thread.join()
        elapsed = self.ui.dim(duration(time.monotonic() - self.start_time))
        mark = {'ok': self.ui.green('✓'), 'fail': self.ui.red('✗'), 'warn': self.ui.yellow('!'),
                'stop': self.ui.yellow('■')}[outcome]
        with self.ui._lock:
            self.ui._live = None
            self._clear()
            if self.fail_detail:
                for line in self.fail_detail:
                    print(self.ui.dim(f'  │ {line}'), file=self.ui.stream)
            if self.failed and outcome == 'ok':
                outcome, mark = 'fail', self.ui.red('✗')
            if not (self.transient and outcome == 'ok'):
                print(f'{mark} {done or self.label}  {elapsed}', file=self.ui.stream, flush=True)
            else:
                self.ui.stream.flush()
            self.ui._show_cursor()


class Progress(Live):
    """tqdm-like bar: label, bar, percentage, count, rate and time left."""

    def __init__(self, ui, label, total, unit, initial=0):
        super().__init__(ui, label)
        self.total, self.unit, self.count, self.initial = total, unit, initial, initial
        self.started = False

    def __enter__(self):
        if not self.started:
            self.start()
            self.started = True
        return self

    def __exit__(self, kind, *_):
        self.close('ok' if kind is None else 'fail')
        return False

    def wrap(self, iterable):
        with self:
            for item in iterable:
                yield item
                self.update()

    def update(self, amount=1, detail=None):
        if not self.started:
            self.__enter__()
        self.count += amount
        if detail is not None:
            self.detail = detail
        self._draw()

    def close(self, outcome='ok'):
        if self.started and not self._stop.is_set():
            unit = f' {self.unit}s' if self.unit not in ('B', '') and self.count != 1 else (
                f' {self.unit}' if self.unit not in ('B', '') else '')
            self.stop(outcome, f'{self.label}  {self.ui.dim(size(self.count, self.unit) + unit)}')

    def line(self):
        elapsed = time.monotonic() - self.start_time
        rate = (self.count - self.initial) / elapsed if elapsed > 0.2 else 0
        width = self.ui.width()
        count = size(self.count, self.unit)
        if self.total:
            fraction = self.count / self.total if self.total else 0
            left = duration((self.total - self.count) / rate) + ' left' if rate and self.count < self.total else ''
            stats = f'{fraction:4.0%}  {count}/{size(self.total, self.unit)}'
            tail = '  '.join(part for part in (
                f'{size(rate, self.unit)}/s' if rate and self.unit == 'B' else '', left) if part)
            room = width - len(self.label) - len(stats) - len(tail) - 8
            if room >= 10:
                cells = min(room, 40)
                line = (f'{self.label}  {self.ui.style(bar(fraction, cells), "36")}  {stats}'
                        f'{"  " + self.ui.dim(tail) if tail else ""}')
                room = width - len(self.label) - cells - len(stats) - len(tail) - 8
                if self.detail and room > 8:
                    detail = self.detail if len(self.detail) <= room else self.detail[:room - 1] + '…'
                    line += f'  {self.ui.dim(detail)}'
                return line
            return f'{self.label}  {stats}'
        spin = self.ui.style(SPINNER[self._frame % len(SPINNER)], '36')
        detail = f'  {self.ui.dim(self.detail)}' if self.detail else ''
        return f'{spin} {self.label}  {count}{" " + self.unit + "s" if self.unit not in ("B", "") else ""}' \
               f'  {self.ui.dim(duration(elapsed))}{detail}'


ui = UI()


def suggest(word, choices):
    """The closest of `choices` to a mistyped `word`, or None."""
    match = difflib.get_close_matches(word, list(choices), n=1, cutoff=0.6)
    return match[0] if match else None


def suggesting_parser(parser):
    """Make an argparse parser (and its subparsers) answer a mistyped command or choice
    with 'did you mean …?'. Call after adding every subparser."""
    original = parser.error

    def error(message, _parser=parser, _original=original):
        match = re.search(r"invalid choice: '([^']*)' \(choose from (.*)\)", message)
        if match:
            choices = re.findall(r"'([^']*)'", match.group(2)) or [c.strip() for c in match.group(2).split(',')]
            close = suggest(match.group(1), choices)
            message = f"unknown choice '{match.group(1)}'; " + (
                f"did you mean '{close}'?" if close else f"choose from {', '.join(choices)}")
        _original(message)

    parser.error = error
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for sub in action.choices.values():
                suggesting_parser(sub)
    return parser


# ── shell entry point ──────────────────────────────────────────────────────
def _cli(argv):
    parser = argparse.ArgumentParser(prog='cli_ui.py', description='Terminal helpers for shell tools.')
    sub = parser.add_subparsers(dest='action', required=True)
    run = sub.add_parser('run', help='run a command behind a spinner (people) or plainly (agents)')
    run.add_argument('--label', required=True)
    run.add_argument('--plain', action='store_true', help='agents: print the label before the output')
    run.add_argument('--hint')
    run.add_argument('--prog')
    run.add_argument('command', nargs=argparse.REMAINDER)
    fail = sub.add_parser('fail', help='print an error (and hint) the house way; exits 1 or --code')
    fail.add_argument('message')
    fail.add_argument('--hint')
    fail.add_argument('--prog')
    fail.add_argument('--code', type=int, default=1)
    for name in ('ok', 'warn', 'note'):
        p = sub.add_parser(name)
        p.add_argument('message')
        p.add_argument('--prog')
    close = sub.add_parser('suggest', help='print the closest choice to WORD, if any')
    close.add_argument('word')
    close.add_argument('choices', nargs='+')
    sub.add_parser('human', help='exit 0 when a person reads stderr')
    args = parser.parse_args(argv)
    if getattr(args, 'prog', None):
        ui.prog = args.prog
    if args.action == 'human':
        return 0 if ui.human else 1
    if args.action == 'suggest':
        match = suggest(args.word, args.choices)
        if match:
            print(match)
        return 0 if match else 1
    if args.action == 'fail':
        ui.error(args.message, args.hint)
        return args.code
    if args.action in ('ok', 'warn', 'note'):
        getattr(ui, args.action)(args.message)
        return 0
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        parser.error('run needs a command after --')
    try:
        return ui.run(command, args.label, plain=args.plain, check=False).returncode or 0
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    sys.exit(_cli(sys.argv[1:]))
