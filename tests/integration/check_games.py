#!/usr/bin/env python3
"""Opt-in live Linux proof. Starts two private KWin services and retains their evidence."""

import argparse
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

HERE = Path(__file__).resolve().parent
CA = HERE.parents[1] / 'ca'


def ca(*args):
    run = subprocess.run([sys.executable, CA, *args], capture_output=True, text=True, timeout=120)
    if run.returncode:
        raise RuntimeError(f'ca {args}: {run.stderr or run.stdout}')
    result = json.loads(run.stdout)
    if not result['ok']:
        raise RuntimeError(result)
    return result


def read_game(game, count):
    path = Path(game['results']) / 'result.json'
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if path.exists():
            report = json.loads(path.read_text())
            if len(report['events']) >= count:
                return report
        time.sleep(0.05)
    raise TimeoutError(f'Expected {count} events in {path}; see {game["app"]["log"]}')


def verify_build(game, build, report):
    save = Path(report['save'])
    if (
        report['display'].lower() != 'wayland'
        or report['driver'] != 'vulkan'
        or report['renderer'] != 'mobile'
        or not report['adapter']
        or not report['hardware']
        or report['wayland'] != game['wayland']
        or report['home'] != game['home']
        or report['build'] != build
        or not save.resolve().is_relative_to(Path(game['home']).parent.resolve())
        or save.read_text() != build
    ):
        raise RuntimeError(f'Unexpected renderer, desktop or save for {build}: {report}')


def verify_inputs(build, report):
    x = 160 if build == 'left' else 320
    events = report['events']
    if (
        len(events) != 3
        or events[0][:2] != ['click', 1]
        or abs(events[0][2] - x) > 2
        or events[1][:2] != [build, True]
        or events[2][:2] != [build, False]
        or report['player_x'] != x
    ):
        raise RuntimeError(f'Unexpected inputs or player position for {build}: {report}')
    return events[1][2], events[2][2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--godot', default='godot')
    parser.add_argument('--plugin')
    args = parser.parse_args()
    godot = shutil.which(args.godot)
    if not godot:
        parser.error('Godot executable missing')
    godot = Path(godot).absolute()
    plugin = ['--plugin', args.plugin] if args.plugin else []
    prefix = 'proof-' + secrets.token_hex(5)
    games = {}
    with tempfile.TemporaryDirectory() as temp, ExitStack() as cleanup:
        for build in ('left', 'right'):
            project = shutil.copytree(HERE / 'godot', Path(temp) / build)
            (project / 'build.txt').write_text(build)
            name = prefix + '-' + build
            game = ca(
                'env', 'game', *plugin, '--cwd', project, name, '--', godot, '--path', project,
                '--display-driver', 'wayland', '--rendering-driver', 'vulkan',
                '--rendering-method', 'mobile', '--audio-driver', 'Dummy', '--max-fps', '30',
            )  # fmt: skip
            cleanup.callback(ca, 'env', 'stop', name)
            games[build] = game
            verify_build(game, build, read_game(game, 0))

        left, right = games.values()
        shared = sorted(set(left['gpu_devices']) & set(right['gpu_devices']))
        if not shared or any(left[k] == right[k] for k in ('wayland', 'home', 'results', 'window')):
            raise RuntimeError(f'Expected separate desktops sharing a GPU: {games}')

        def act(build):
            game = games[build]
            target = ('--window', game['window'])
            desktop = ('--environment', game['name'])
            x = '160' if build == 'left' else '320'
            ca(*desktop, 'click', *target, '--x', x, '--y', '150')
            ca(*desktop, 'key', *target, build, '--duration', '1')

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(act, games))

        intervals = []
        for build, game in games.items():
            report = read_game(game, 3)
            verify_build(game, build, report)
            intervals.append(verify_inputs(build, report))
            game['report'] = report
            ca('--environment', game['name'], 'capture', '--window', game['window'],
               Path(game['results']) / 'frame.png')  # fmt: skip
        start, end = zip(*intervals)
        overlap = min(end) - max(start)
        if overlap <= 0 or left['report']['adapter'] != right['report']['adapter']:
            raise RuntimeError(f'Expected overlapping key holds on the same adapter: {games}')
    print(
        json.dumps(
            {'ok': True, 'shared_devices': shared, 'overlap_s': overlap, 'games': games}, indent=2
        )
    )


if __name__ == '__main__':
    main()
