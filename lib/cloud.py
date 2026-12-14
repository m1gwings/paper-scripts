"""GitHub Actions client: dispatch a uniquely identified job and wait for its result."""
import argparse
import json
import os
import re
import subprocess
import time
import urllib.parse
import uuid

from cli_ui import ui

LABELS = {'sync': 'Sync with Overleaf on GitHub Actions', 'publish': 'Publish on GitHub Actions',
          'notification': 'Send the notification through GitHub Actions'}
RUN = {}  # The followed run, so an interrupted wait can say how to reattach.


def run(*args, capture=True, data=None):
    result = subprocess.run(args, input=data, text=True, capture_output=capture)
    if result.returncode:
        # Authentication tools can print URLs/credentials; keep diagnostics private.
        raise RuntimeError(f'{args[0]} failed. Check authentication, access, and repository configuration.')
    return result.stdout.strip() if capture else ''


def repository():
    url = run('git', 'remote', 'get-url', 'github')
    match = re.fullmatch(r'(?:https://github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?', url)
    if not match:
        raise RuntimeError('The github remote must be a credential-free github.com URL.')
    return match[1]


def github_api(repo):
    def call(path, body=None):
        args = ['gh', 'api', path]
        if body is not None:
            args += ['--method', 'POST', '--input', '-']
        result = run(*args, data=json.dumps(body) if body is not None else None)
        return json.loads(result) if result else None
    return call


def progress(api, repo, run):
    """What the run does now, for people: its status or current job step."""
    if run is None:
        return 'waiting for the run to start'
    if run['status'] != 'in_progress':
        return run['status'].replace('_', ' ')
    try:
        jobs = api(f'repos/{repo}/actions/runs/{run["id"]}/jobs').get('jobs', [])
    except (RuntimeError, ValueError, AttributeError):
        return 'in progress'
    for job in jobs:
        if job.get('status') == 'in_progress':
            steps = job.get('steps') or []
            current = next((step for step in steps if step.get('status') == 'in_progress'), None)
            if current:
                return f'step {current.get("number", "?")}/{len(steps)}: {current.get("name", "")}'
            return job.get('name', 'in progress')
    return 'in progress'


def dispatch_and_wait(repo, endpoint, inputs, run_title, operation, timeout, api,
                      sleep=time.sleep, clock=time.monotonic):
    default = api(f'repos/{repo}')['default_branch']
    # workflow_dispatch is sent only to the trusted default branch.
    api(endpoint + '/dispatches', {'ref': default, 'inputs': inputs})
    RUN.clear()
    RUN.update(repo=repo, workflow=endpoint.rsplit('/', 1)[-1],
               then=', then paper sync' if operation in ('sync', 'publish') else '')
    if not ui.human:
        print(f'Requested {operation}; waiting for GitHub Actions ({inputs["request_id"]}).', flush=True)
        return wait(repo, endpoint, run_title, timeout, api, sleep, clock)
    # People follow the run live; Ctrl-C detaches and says how to reattach.
    with ui.step(LABELS.get(operation, f'Run {operation} on GitHub Actions')) as live:
        return wait(repo, endpoint, run_title, timeout, api, sleep, clock, live)


def wait(repo, endpoint, run_title, timeout, api, sleep, clock, live=None):
    deadline = clock() + timeout
    seen = None
    while clock() < deadline:
        if seen is None:
            runs = api(endpoint + '/runs?event=workflow_dispatch&per_page=100')['workflow_runs']
            matches = [r for r in runs if r['display_title'] == run_title]
            if len(matches) > 1:
                raise RuntimeError('Multiple matching runs found; inspect Actions before retrying.')
            if matches:
                seen = matches[0]
                RUN['id'] = seen.get('id')
                if live:
                    ui.note(seen['html_url'])
                else:
                    print(seen['html_url'], flush=True)
        else:
            seen = api(f'repos/{repo}/actions/runs/{seen["id"]}')
        if live:
            live.update(progress(api, repo, seen))
        if seen and seen['status'] == 'completed':
            if seen['conclusion'] != 'success':
                raise RuntimeError('CI did not complete successfully. Inspect the run; no local success is assumed.')
            return seen
        sleep(5)
    raise RuntimeError('Timed out waiting for CI. The job may still run; inspect Actions before retrying.')


def request(operation, branch='', sha='', timeout=1800, api=None, sleep=time.sleep, clock=time.monotonic):
    repo = repository()
    api = api or github_api(repo)
    request_id = uuid.uuid4().hex
    return dispatch_and_wait(
        repo,
        f'repos/{repo}/actions/workflows/paper-publish.yml',
        {'operation': operation, 'branch': branch, 'sha': sha, 'request_id': request_id},
        f'paper-{operation}-{request_id}', operation, timeout, api, sleep, clock)


def notification(title, message, url='', timeout=300, api=None, sleep=time.sleep, clock=time.monotonic):
    if not title or len(title) > 250:
        raise ValueError('Notification title must contain 1 to 250 characters.')
    if not message or len(message) > 1024:
        raise ValueError('Notification message must contain 1 to 1024 characters.')
    if len(url) > 512:
        raise ValueError('Notification URL must contain at most 512 characters.')
    if url:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError('Notification URL must be HTTPS without embedded credentials.')
    repo = repository()
    api = api or github_api(repo)
    request_id = uuid.uuid4().hex
    return dispatch_and_wait(
        repo,
        f'repos/{repo}/actions/workflows/paper-notify.yml',
        {'request_id': request_id, 'title': title, 'message': message, 'url': url},
        f'paper-notify-{request_id}', 'notification', timeout, api, sleep, clock)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('operation', choices=['sync', 'publish', 'notify'])
    parser.add_argument('--branch', default='')
    parser.add_argument('--sha', default='')
    parser.add_argument('--title')
    parser.add_argument('--message')
    parser.add_argument('--url', default='')
    args = parser.parse_args()
    try:
        if args.operation == 'notify':
            if args.title is None or args.message is None:
                parser.error('notify requires --title and --message')
            notification(args.title, args.message, args.url)
        else:
            request(args.operation, args.branch, args.sha)
    except (RuntimeError, OSError, KeyError, ValueError) as exc:
        if not ui.human:
            parser.exit(1, f'paper cloud: {exc}\n')
        ui.prog = 'paper'
        ui.error(str(exc), hint=run_hint('--log-failed' if 'did not complete' in str(exc) else None))
        parser.exit(1)
    except KeyboardInterrupt:
        ui.prog = 'paper'
        ui.error('Stopped waiting; the GitHub Actions run continues.', hint=run_hint())
        parser.exit(130)


def run_hint(view=None):
    """The command that shows the dispatched run, then the paper command that catches up."""
    if not RUN.get('repo'):
        return None
    if not RUN.get('id'):
        return f'gh run list --repo {RUN["repo"]} --workflow {RUN["workflow"]}{RUN["then"]}'
    if view:
        return f'gh run view {RUN["id"]} --repo {RUN["repo"]} {view}'
    return f'gh run watch {RUN["id"]} --repo {RUN["repo"]}{RUN["then"]}'


if __name__ == '__main__':
    main()
