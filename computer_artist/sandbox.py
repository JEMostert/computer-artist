"""Opt-in local Docker Sandboxes transport for the private Linux box."""

import argparse
import json
import re
import subprocess
import sys
import time
import uuid

from . import box
from .environments import check_name
from .files import atomic_json, directory_lock

DESKTOP = 'ca-desktop'
IMAGE = 'computer-artist-box:local'
CONTAINERFILE = 'containers/linux-box/Containerfile'


def add_command(actions):
    parser = actions.add_parser('sbx', help='Private KWin in a local Docker Sandbox microVM')
    commands = parser.add_subparsers(dest='operation', required=True)
    commands.add_parser('list', help='List managed sandboxes')
    commands.add_parser('doctor', help='Check sbx and optionally a desktop').add_argument(
        'name', nargs='?'
    )
    for op, description in (
        ('create', 'Provision a mountless shell sandbox'),
        ('start', 'Start the VM and desktop, building the Linux box on first use'),
        ('status', 'Check the VM and private desktop'),
        ('stop', 'Stop the sandbox, preserving its files'),
        ('remove', 'Delete a stopped sandbox and all its data'),
        ('exec', 'Launch an application with ca env exec NAME [options] -- COMMAND ...'),
        ('ca', 'Run ca --environment NAME COMMAND ... inside the desktop'),
        ('read', 'Stream a file from the desktop to stdout'),
    ):
        sub = commands.add_parser(op, help=description, description=description)
        sub.add_argument('name')
        if op == 'remove':
            sub.add_argument('--yes', action='store_true')
        elif op in ('exec', 'ca'):
            sub.add_argument('argv', nargs=argparse.REMAINDER)
        elif op == 'read':
            sub.add_argument('path')


def sbx(*args, data=None, timeout=60, stream=False):
    """Run local sbx. Never retry a failed operation on another backend."""
    try:
        result = subprocess.run(
            ['sbx', '--no-input', *args],
            input=data,
            stdin=None if stream or data is not None else subprocess.DEVNULL,
            capture_output=not stream,
            timeout=timeout,
        )
    except FileNotFoundError:
        raise RuntimeError('Install Docker Sandboxes (sbx) and run sbx login') from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'sbx {args[0]} timed out after {timeout}s') from None
    if stream:
        return result.returncode
    output = result.stdout.decode(errors='replace').strip()
    # diagnose exits 1 with a complete JSON report when a prerequisite fails.
    if args == ('diagnose', '--json') and result.returncode == 1 and output:
        report = json.loads(output)
        if isinstance(report, dict) and report.get('summary', {}).get('fail'):
            return output
    if result.returncode:
        detail = result.stderr.decode(errors='replace').strip() or output
        raise RuntimeError(f'sbx {args[0]} failed ({result.returncode}): {detail[-2000:]}')
    return output


def docker(vm, *args, data=None, timeout=60, stream=False):
    flags = ['-i'] if data is not None or (stream and '-i' in args[:2]) else []
    command = ['exec', '--no-progress', *flags, vm, 'docker', *args]
    return sbx(*command, data=data, timeout=timeout, stream=stream)


def inventory():
    rows = json.loads(sbx('ls', '--json'))
    if not isinstance(rows, list) or not all(isinstance(r, dict) and r.get('name') for r in rows):
        raise RuntimeError('Expected sbx ls --json to return an array; check the sbx version')
    return {r['name']: r for r in rows}


def doctor(args):
    version = sbx('version')
    diagnostics = json.loads(sbx('diagnose', '--json', timeout=120))
    checks = diagnostics.get('checks')
    if not isinstance(checks, list):
        raise RuntimeError('Unexpected sbx diagnose response; run sbx diagnose')
    if any(str(check.get('status')).lower() in ('fail', 'failed', 'error') for check in checks):
        # Inventory also needs authentication and would hide the diagnostic hints.
        return {'ok': False, 'backend': 'sbx', 'version': version, 'checks': checks}
    if args.name:
        reply = lifecycle(args)
    else:
        inventory()
        reply = {'ok': True, 'backend': 'sbx'}
    return {**reply, 'version': version, 'checks': checks}


def state(rows, vm):
    if vm not in rows:
        return 'missing'
    row = rows[vm]
    value = str(row.get('status') or row.get('state') or '').lower()
    if not value and isinstance(row.get('running'), bool):
        return 'running' if row['running'] else 'stopped'
    if value not in ('running', 'stopped'):
        raise RuntimeError(f'Unexpected state for {vm}: {value!r}; inspect sbx ls --json')
    return value


def registry():
    return box.root() / '.sbx'


def prefix(name):
    return 'ca-' + name.lower().replace('_', '-')[:40] + '-'


def lookup(name):
    path = registry() / f'{check_name(name)}.json'
    if not path.is_file():
        raise ValueError(f'No managed sandbox for {name}; use ca env sbx create {name}')
    vm = json.loads(path.read_text())['sandbox']
    if not re.fullmatch(prefix(name) + '[0-9a-f]{16}', vm):
        raise ValueError(f'Invalid sandbox record for {name}')
    return vm


def context():
    # A committed snapshot preserves Unix executable bits even on Windows, and
    # excludes local workspace files, generated evidence and untracked secrets.
    result = subprocess.run(
        [
            'git',
            'archive',
            '--format=tar',
            'HEAD',
            '--',
            *box.SOURCES,
            'scripts/build-plugin.sh',
            'plugin',
            'computer_artist',
        ],
        cwd=box.checkout(),
        capture_output=True,
        timeout=30,
    )
    if result.returncode:
        raise RuntimeError(
            'Cannot archive Linux box sources: ' + result.stderr.decode(errors='replace')
        )
    return result.stdout


def container_state(vm):
    return docker(vm, 'ps', '-a', '--filter', f'name=^/{DESKTOP}$', '--format', '{{.State}}')


def probe(vm, name):
    # The inner route verifies the plugin's environment identity before listing windows.
    result = docker(vm, 'exec', DESKTOP, 'ca', '--environment', name, 'windows', timeout=15)
    reply = json.loads(result)
    if (
        not isinstance(reply, dict)
        or not reply.get('ok')
        or not isinstance(reply.get('windows'), list)
    ):
        raise RuntimeError('Private desktop did not return a window list')


def start(vm, name, current):
    try:
        sbx('run', '--detach', '--no-progress', '--name', vm, timeout=180)
        desktop = container_state(vm)
        if not desktop:
            build = ['build', '--platform', box.PLATFORM, '-t', IMAGE, '-f', CONTAINERFILE, '-']
            docker(vm, *build, data=context(), timeout=3600)
            run = ['run', '-d', '--name', DESKTOP, '--platform', box.PLATFORM]
            docker(vm, *run, '--init', '--shm-size=512m', IMAGE, name, timeout=120)
        elif desktop in ('exited', 'created'):
            docker(vm, 'start', DESKTOP, timeout=120)
        elif desktop != 'running':
            raise RuntimeError(f'Unexpected desktop container state: {desktop}')
        deadline = time.monotonic() + 60
        while True:
            try:
                probe(vm, name)
                return
            except (RuntimeError, ValueError) as error:
                if container_state(vm) != 'running' or time.monotonic() >= deadline:
                    log = docker(vm, 'logs', '--tail', '30', DESKTOP)
                    raise RuntimeError(f'KWin startup failed: {error}\n{log[-1500:]}') from error
                time.sleep(1)
    except BaseException as error:
        # Keep the VM and build cache for diagnosis. Never stop a previously live VM.
        if current == 'stopped':
            try:
                sbx('stop', vm, timeout=120)
            except RuntimeError as cleanup:
                raise RuntimeError(
                    f'{error}; cleanup failed: {cleanup}; check sbx ls for {vm}'
                ) from error
        raise


def forward(args, vm):
    if args.operation == 'read':
        return docker(vm, 'exec', DESKTOP, 'cat', '--', args.path, stream=True, timeout=None)
    if not args.argv:
        raise ValueError(f'Provide a command after ca env sbx {args.operation} {args.name}')
    if args.operation == 'exec':
        # argparse strips a separator immediately following NAME.
        argv = args.argv if args.argv[0].startswith('-') else ['--', *args.argv]
        if '--on-host' in argv[: argv.index('--') if '--' in argv else len(argv)]:
            raise ValueError('--on-host is unavailable in a sandbox')
        result = docker(vm, 'exec', DESKTOP, 'ca', 'env', 'exec', args.name, *argv, timeout=None)
        reply = json.loads(result)
        print(result)
        return 0 if reply.get('ok') else 1
    flags = ['-i'] if sys.stdin and not sys.stdin.isatty() else []
    command = ['exec', *flags, DESKTOP, 'ca', '--environment', args.name, *args.argv]
    return docker(vm, *command, stream=True, timeout=None)


def lifecycle(args):
    op, name = args.operation, args.name
    path = registry() / f'{name}.json'
    info = {'ok': True, 'backend': 'sbx', 'name': name}
    if op == 'create':
        if path.exists():
            raise ValueError(f'Sandbox {name} already defined')
        vm = prefix(name) + uuid.uuid4().hex[:16]
        try:
            flags = ['--name', vm, '--skills', 'off', '--static-mcp', 'none']
            sbx('create', *flags, 'shell', timeout=600)
            atomic_json(path, {'sandbox': vm})
        except Exception as error:
            raise RuntimeError(f'{error}; check sbx ls for {vm} before retrying') from error
        return {**info, 'sandbox': vm, 'created': True}
    vm = lookup(name)
    info['sandbox'] = vm
    current = state(inventory(), vm)
    if op == 'remove':
        if not args.yes or current == 'running':
            raise ValueError('Stop the sandbox first and pass --yes to remove it and its data')
        if current != 'missing':
            sbx('rm', '--force', vm, timeout=180)
        path.unlink()
        return {**info, 'removed': True}
    if current == 'missing':
        raise RuntimeError(
            f'Sandbox {vm} is missing; use ca env sbx remove {name} --yes to forget it'
        )
    if op == 'start':
        start(vm, name, current)
        return {**info, 'running': True}
    if op == 'stop':
        if current == 'running':
            sbx('stop', vm, timeout=120)
        return {**info, 'running': False}
    if op in ('doctor', 'status'):
        info.update(vm_state=current, running=False)
        if current == 'running':
            info['desktop'] = container_state(vm)
            if info['desktop'] != 'running':
                return {
                    **info,
                    'ok': False,
                    'error': 'Desktop unavailable; run ca env sbx start ' + name,
                }
            probe(vm, name)
            info['running'] = True
        return info
    if current != 'running':
        raise ValueError(f'Sandbox is stopped; use ca env sbx start {name}')
    return forward(args, vm)


def dispatch(args):
    op = args.operation
    if op == 'list':
        rows = inventory()
        items = []
        for path in sorted(registry().glob('*.json')):
            vm = lookup(path.stem)
            items.append({'name': path.stem, 'sandbox': vm, 'vm_state': state(rows, vm)})
        reply = {'ok': True, 'environments': items}
    elif op == 'doctor':
        reply = doctor(args)
    elif op in ('create', 'start', 'stop', 'remove'):
        with directory_lock(registry(), check_name(args.name) + '.lock'):
            reply = lifecycle(args)
    else:
        reply = lifecycle(args)
    if isinstance(reply, int):
        return reply
    print(json.dumps(reply, indent=2))
    return 0 if reply['ok'] else 1
