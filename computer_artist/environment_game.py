"""One trusted Linux build per fresh private desktop, sharing host graphics devices."""

import re
import time
from pathlib import Path

from .client import Client
from .environments import exchange, locations, route, start, stop_after_failure
from .workspace import Workspace


def graphics_devices(pid):
    """Report device access by the game itself. Only the engine can attest its renderer."""
    devices = set()
    for fd in Path(f'/proc/{pid}/fd').iterdir():
        try:
            path = str(fd.readlink())
        except FileNotFoundError:  # The game closed it during enumeration.
            continue
        if re.fullmatch(r'/dev/(dri/renderD[0-9]+|nvidia[0-9]+)', path):
            devices.add(path)
    return sorted(devices)


def wait_game(client, runtime, app, timeout):
    deadline = time.monotonic() + timeout
    reason = 'no native Wayland toplevel belonging to the game process'
    while time.monotonic() < deadline:
        record = exchange(runtime, {'op': 'app', 'app': app['id']})['app']
        if not record['alive'] or record['pid'] != app['pid']:
            raise RuntimeError(f'Game exited or changed process; see {app["log"]}')
        windows = client.request('windows')['windows']
        targets = [w for w in windows if w['pid'] == app['pid'] and w['role'] == 'toplevel']
        if len(targets) > 1:
            raise RuntimeError('Game has multiple toplevel windows; refusing ambiguous input')
        if targets:
            window = targets[0]
            if not window['native']:
                raise RuntimeError('Game input requires native Wayland')
            reason = f'window unavailable for input: {window.get("host_restrictions")}'
            if window['visible'] and window['host_acquirable']:
                devices = graphics_devices(app['pid'])
                if devices:
                    return window, devices, windows
                reason = 'no open GPU render device'
        time.sleep(0.1)
    raise TimeoutError(f'Game startup timed out ({reason}); see {app["log"]}')


def game(args):
    name = args.name
    state, runtime = locations(name)
    cwd = (args.cwd or Path.cwd()).expanduser().resolve()
    if not args.argv or not args.argv[0]:
        raise ValueError('Use ca env game NAME -- executable [arguments]')
    if not cwd.is_dir() or not state.is_absolute() or not runtime.is_absolute():
        raise ValueError('Game needs an existing working directory and absolute environment roots')
    if not 0 < args.timeout <= 900:
        raise ValueError('Game timeout must be positive and at most 900 seconds')

    # Reserve the name before starting. Never stop or repurpose an existing desktop.
    start(args, fresh=True)
    try:
        info = route(name)
        if (
            info['kind'] != 'host'
            or info['xwayland']
            or info['display']
            or info['state'] != str(state)
            or info['wayland'] != str(runtime / 'shared/wayland')
            or info['socket'] != str(runtime / 'control')
        ):
            raise RuntimeError('Game requires its own native Wayland desktop')
        results = state / 'results'
        results.mkdir(mode=0o700)
        tmp = runtime / 'tmp'
        tmp.mkdir(mode=0o700, exist_ok=True)
        request = {
            'op': 'exec',
            'argv': args.argv,
            'cwd': str(cwd),
            'env': {
                'HOME': str(state / 'home'),
                'TMPDIR': str(tmp),
                'CA_GAME_RESULTS': str(results),
                'SDL_VIDEODRIVER': 'wayland',
                'SDL_VIDEO_DRIVER': 'wayland',
            },
        }
        with Client(info['socket'], lane='host', deadline=args.timeout + 10) as client:
            if client.request('capabilities').get('environment') != name:
                raise RuntimeError('Game desktop identity changed')
            app = exchange(runtime, request)['app']
            window, devices, windows = wait_game(client, runtime, app, args.timeout)
            store = Workspace(info['window_dir'], info['output_dir'])
            store.assign(window['id'], 'game', windows)
        return {
            'ok': True,
            'name': name,
            'app': app,
            'window': window['id'],
            'wayland': info['wayland'],
            'gpu_devices': devices,
            'home': str(state / 'home'),
            'results': str(results),
            'next': f'ca --environment {name} observe --window game',
        }
    except BaseException as error:
        stop_after_failure(name, error)
        raise
