import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from computer_artist import environment_game, environments
from computer_artist.cli import main
from computer_artist.containers import Runtime


def flags(**values):
    names = ('recipe', 'image', 'containerfile', 'context', 'project', 'workdir', 'cpus', 'memory')
    names += ('width', 'height', 'network', 'xwayland', 'gpu', 'mount', 'env')
    return Namespace(**{name: values.get(name) for name in names})


class EnvironmentDefinitionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()  # macOS temp folders are symlinks.
        patcher = patch.dict(
            os.environ,
            CA_ENVIRONMENTS_DIR=str(self.root / 'environments'),
            XDG_RUNTIME_DIR=str(self.root / 'runtime'),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop('CA_HOST_RUNTIME_DIR', None)

    def test_project_mounts_at_the_same_path_and_sets_workdir(self):
        project = self.root / 'project'
        (project / 'assets').mkdir(parents=True)
        definition = environments.normalize(
            {'image': 'alpine', 'project': '.', 'mounts': ['assets:/data:ro'], 'memory': '2g'},
            project,
        )
        self.assertEqual(
            definition['mounts'],
            [
                {'source': str(project), 'target': str(project), 'mode': 'rw'},
                {'source': str(project / 'assets'), 'target': '/data', 'mode': 'ro'},
            ],
        )
        self.assertEqual(definition['workdir'], str(project))

    def test_invalid_definitions_are_refused(self):
        cases = [
            {'unknown': 1},
            {'image': 'a', 'containerfile': 'Containerfile'},
            {'mounts': ['.']},
            {'image': 'a', 'mounts': ['missing']},
            {'image': 'a', 'mounts': ['.:relative']},
            {'image': 'a', 'memory': 'lots'},
            {'image': 'a', 'network': 'bridge'},
            {'width': 100},
            {'apps': [{'command': []}]},
            {'apps': [{'command': 'x', 'surprise': True}]},
            {'env': {'BAD KEY': 'x'}},
        ]
        for data in cases:
            with self.subTest(data=data), self.assertRaises(ValueError):
                environments.normalize(data, self.root)

    def test_recipe_paths_follow_the_recipe_and_flags_update_it(self):
        folder = self.root / 'recipes'
        folder.mkdir()
        (folder / 'Containerfile').write_text('FROM alpine\n')
        (folder / 'env.toml').write_text(
            'containerfile = "Containerfile"\n'
            'project = "."\n'
            'cpus = 2\n'
            '[env]\nMODE = "test"\n'
            '[[apps]]\ncommand = "foot --title term"\nwait_window = true\nname = "term"\n'
        )
        definition = environments.define('web', flags(recipe=folder / 'env.toml', memory='1g'))
        self.assertEqual(definition['containerfile'], str(folder / 'Containerfile'))
        self.assertEqual(definition['context'], str(folder))
        self.assertEqual(definition['env'], {'MODE': 'test'})
        self.assertEqual(definition['memory'], '1g')
        self.assertEqual(definition['apps'][0]['command'], ['foot', '--title', 'term'])
        self.assertEqual(definition['apps'][0]['wait_window'], '')
        self.assertEqual(definition['recipe'], str(folder / 'env.toml'))
        # Flags alone update the stored definition and keep its provenance.
        updated = environments.define('web', flags(cpus=4.0))
        self.assertEqual((updated['cpus'], updated['memory']), (4.0, '1g'))
        self.assertEqual(updated['recipe'], str(folder / 'env.toml'))
        self.assertEqual(environments.stored('web'), updated)

    def test_container_sees_only_the_shared_sockets_and_declared_folders(self):
        project = self.root / 'project'
        project.mkdir()
        definition = environments.normalize(
            {'image': 'alpine', 'project': str(project), 'cpus': 2, 'network': 'host'}, self.root
        )
        state, runtime = environments.locations('web')
        engine = Runtime('podman')
        command = environments.container_command(
            'web', definition, 'alpine', state, runtime, engine
        )
        volumes = [command[i + 1] for i, arg in enumerate(command) if arg == '--volume']
        self.assertIn(f'{runtime / "shared"}:{runtime / "shared"}', volumes)
        self.assertIn(f'{project}:{project}:rw', volumes)
        self.assertFalse(any(v.startswith(f'{runtime}:') for v in volumes))
        for expected in ('--userns=keep-id', '--init', '--network=host'):
            self.assertIn(expected, command)
        self.assertEqual(command[command.index('--cpus') + 1], '2')
        env = [command[i + 1] for i, arg in enumerate(command) if arg == '--env']
        self.assertIn(f'WAYLAND_DISPLAY={runtime / "shared/wayland"}', env)
        self.assertNotIn('CA_SOCKET', ' '.join(env))
        self.assertEqual(command[-4:], ['--entrypoint', 'sleep', 'alpine', '2147483647'])

    def test_remove_requires_confirmation_and_a_stopped_environment(self):
        environments.define('gone', flags())
        with patch.object(environments, 'run'):  # No systemctl on every test host.
            with self.assertRaisesRegex(ValueError, '--yes'):
                environments.remove('gone', False)
            environments.remove('gone', True)
        self.assertIsNone(environments.stored('gone'))

    def test_remove_refuses_unless_the_manager_is_known_stopped(self):
        environments.define('live', flags())
        state, _ = environments.locations('live')
        with patch.object(environments, 'exchange', side_effect=TimeoutError()):
            with self.assertRaisesRegex(ValueError, 'not responding'):
                environments.remove('live', True)
        active = MagicMock(stdout='active\n')
        with patch.object(environments, 'run', return_value=active) as run:
            with self.assertRaisesRegex(ValueError, 'still active'):
                environments.remove('live', True)
        self.assertIn('is-active', run.call_args.args[0])
        with (
            patch.object(environments, 'exchange', return_value={'running': True}),
            self.assertRaisesRegex(ValueError, 'running'),
        ):
            environments.remove('live', True)
        self.assertTrue(state.exists())
        with patch.object(environments, 'run', return_value=MagicMock(stdout='inactive\n')):
            environments.remove('live', True)
        self.assertFalse(state.exists())

    def test_start_refuses_when_the_manager_is_not_responding(self):
        environments.define('slow', flags())
        with (
            patch.object(environments, 'exchange', side_effect=TimeoutError()),
            self.assertRaisesRegex(ValueError, 'not responding'),
        ):
            environments.start(Namespace(name='slow', **vars(flags())))


class EnvironmentCommandTest(unittest.TestCase):
    def setUp(self):
        # These cover the Linux backend; macOS and Windows route to boxes (test_box).
        patcher = patch('computer_artist.box.enabled', return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_environment_selects_its_private_host_lane_and_shares_fragments(self):
        info = {
            'name': 'web',
            'kind': 'container',
            'socket': '/private/control',
            'window_dir': '/private/window',
            'output_dir': '/private/output',
        }
        for argv, lane in ((['windows'], 'host'), (['--agent', 'windows'], 'agent')):
            client = MagicMock()
            client.__enter__.return_value = client
            client.request.return_value = {'ok': True, 'windows': []}
            client.present_windows.side_effect = lambda windows: windows
            with (
                self.subTest(argv=argv),
                patch.dict(os.environ),
                patch('computer_artist.environments.route', return_value=info),
                patch('computer_artist.cli.Client', return_value=client) as factory,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(main(['--environment', 'web', *argv]), 0)
                self.assertEqual(factory.call_args.args[0], '/private/control')
                self.assertEqual(factory.call_args.kwargs['lane'], lane)
                self.assertEqual(factory.call_args.kwargs['window_dir'], '/private/window')
                self.assertNotEqual(os.environ['CA_FRAGMENT_ROOT'], '/private/window')

    def test_environment_never_combines_with_an_explicit_socket(self):
        with (
            patch('computer_artist.environments.route') as route,
            redirect_stdout(io.StringIO()),
            patch('sys.stderr', io.StringIO()) as error,
        ):
            self.assertEqual(main(['--environment', 'web', '--socket', '/x', 'windows']), 1)
        route.assert_not_called()
        self.assertIn('cannot be combined', error.getvalue())

    def test_stopped_environment_is_an_error_not_a_fallback(self):
        with (
            patch(
                'computer_artist.environments.status',
                return_value={'ok': True, 'running': False},
            ),
            patch('computer_artist.cli.Client') as client,
            patch('sys.stderr', io.StringIO()) as error,
        ):
            self.assertEqual(main(['--environment', 'web', 'windows']), 1)
        client.assert_not_called()
        self.assertIn('not running', error.getvalue())


@unittest.skipUnless(sys.platform == 'linux', 'Linux host games')
class GameTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(
            os.environ,
            CA_ENVIRONMENTS_DIR=str(self.root),
            CA_HOST_RUNTIME_DIR=str(self.root / 'run'),
            CA_ENVIRONMENT_BACKEND='',
        )
        env.start()
        self.addCleanup(env.stop)
        self.state, self.runtime = environments.locations('blue')
        self.info = {
            'kind': 'host',
            'xwayland': False,
            'display': None,
            'state': str(self.state),
            'wayland': str(self.runtime / 'shared/wayland'),
            'socket': str(self.runtime / 'control'),
            'window_dir': str(self.state / 'window'),
            'output_dir': str(self.state / 'output'),
        }
        self.window = {
            'pid': 12,
            'id': 'w1',
            'native': True,
            'role': 'toplevel',
            'visible': True,
            'host_acquirable': True,
        }
        self.client = MagicMock()
        self.client.request.side_effect = lambda op: (
            {'environment': 'blue'} if op == 'capabilities' else {'windows': [self.window]}
        )
        self.app = {'id': 'a1', 'alive': True, 'pid': 12, 'log': 'app.log'}
        self.args = Namespace(name='blue', argv=['game'], cwd=None, timeout=1)

    def test_existing_name_even_stopped_is_never_repurposed_or_stopped(self):
        self.state.mkdir()
        with (
            patch.object(environments, 'run') as command,
            self.assertRaisesRegex(ValueError, 'unused'),
        ):
            environment_game.game(self.args)
        command.assert_not_called()

    def test_cli_starts_private_build_and_binds_only_its_window(self):
        self.state.mkdir()
        self.runtime.mkdir(parents=True)
        with (
            patch.object(environment_game, 'start') as start,
            patch.object(environment_game, 'route', return_value=self.info),
            patch.object(environment_game, 'exchange', return_value={'app': self.app}) as exchange,
            patch.object(
                environment_game, 'graphics_devices', return_value=['/dev/dri/renderD128']
            ),
            patch.object(environment_game, 'Client') as client,
            patch.object(environment_game, 'stop_after_failure') as stop,
            redirect_stdout(io.StringIO()) as output,
        ):
            client.return_value.__enter__.return_value = self.client
            code = main(['env', 'game', '--cwd', str(self.root), 'blue', '--', 'game', '--foo'])
        self.assertEqual(code, 0)
        self.assertTrue(start.call_args.kwargs['fresh'])
        self.assertEqual(client.call_args.args[0], str(self.runtime / 'control'))
        request = exchange.call_args_list[0].args[1]
        self.assertEqual(request['argv'], ['game', '--foo'])
        self.assertEqual(request['cwd'], str(self.root))
        self.assertEqual(request['env']['HOME'], str(self.state / 'home'))
        self.assertEqual(request['env']['TMPDIR'], str(self.runtime / 'tmp'))
        self.assertEqual(request['env']['CA_GAME_RESULTS'], str(self.state / 'results'))
        self.assertEqual(json.loads(output.getvalue())['results'], str(self.state / 'results'))
        self.assertEqual(json.loads((self.state / 'window/names.json').read_text()), {'game': 'w1'})
        stop.assert_not_called()

    def test_reject_substituted_display_before_exec_and_stop_own_service(self):
        for changed in (
            {'socket': '/host'},
            {'xwayland': True},
            {'display': ':0'},
            {'kind': 'container'},
        ):
            with (
                self.subTest(changed),
                patch.object(environment_game, 'start'),
                patch.object(environment_game, 'route', return_value=self.info | changed),
                patch.object(environment_game, 'exchange') as exchange,
                patch.object(environment_game, 'stop_after_failure') as stop,
                self.assertRaisesRegex(RuntimeError, 'native Wayland'),
            ):
                environment_game.game(self.args)
            exchange.assert_not_called()
            stop.assert_called_once()

    def test_refuse_non_native_wrong_process_ambiguous_unavailable_or_no_gpu(self):
        for windows in (
            [self.window | {'native': False}],
            [self.window | {'pid': 45}],
            [self.window, self.window | {'id': 'w2'}],
            [self.window | {'host_acquirable': False}],
            [self.window],
        ):
            with (
                self.subTest(windows=windows),
                patch.object(environment_game, 'exchange', return_value={'app': self.app}),
                patch.object(
                    environment_game,
                    'graphics_devices',
                    return_value=[] if windows == [self.window] else ['/dev/dri/renderD128'],
                ),
                patch.object(environment_game.time, 'monotonic', side_effect=[0, 0, 2]),
                patch.object(environment_game.time, 'sleep'),
                self.assertRaises((TimeoutError, RuntimeError)),
            ):
                self.client.request.side_effect = None
                self.client.request.return_value = {'windows': windows}
                environment_game.wait_game(self.client, self.runtime, self.app, 1)

    def test_graphics_devices_exclude_control_nodes_and_closed_files(self):
        files = [MagicMock() for _ in range(5)]
        for fd, path in zip(
            files, ('/dev/nvidiactl', '/dev/dri/renderD128', '/dev/nvidia1', '/dev/input/event1')
        ):
            fd.readlink.return_value = Path(path)
        files[-1].readlink.side_effect = FileNotFoundError()
        with patch.object(Path, 'iterdir', return_value=files):
            self.assertEqual(
                environment_game.graphics_devices(123), ['/dev/dri/renderD128', '/dev/nvidia1']
            )

    def test_proof_rejects_software_and_crossed_input(self):
        from tests.integration.check_games import verify_build, verify_inputs

        report = {
            'events': [['click', 1, 160], ['left', True, 1], ['left', False, 2]],
            'player_x': 160,
        }
        self.assertEqual(verify_inputs('left', report), (1, 2))
        with self.assertRaises(RuntimeError):
            verify_inputs('right', report)
        report['events'].append(['right', True, 3])
        with self.assertRaises(RuntimeError):
            verify_inputs('left', report)
        with self.assertRaisesRegex(RuntimeError, 'renderer'):
            verify_build(
                {},
                'left',
                {
                    'save': '/tmp/save',
                    'display': 'wayland',
                    'driver': 'vulkan',
                    'renderer': 'mobile',
                    'adapter': 'llvmpipe',
                    'hardware': False,
                },
            )


class ManagerTest(unittest.TestCase):
    def setUp(self):
        # Never start the host's real AT-SPI registry from these tests.
        patcher = patch('computer_artist.environment_service.REGISTRY_PATHS', ())
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_host_applications_report_exit_status_and_logs(self):
        from computer_artist.environment_service import Manager

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'state/logs/apps').mkdir(parents=True)
            (root / 'runtime/shared').mkdir(parents=True)
            config = {
                'name': 'web',
                'runtime': str(root / 'runtime'),
                'state': str(root / 'state'),
                'width': 800,
                'height': 600,
                'xwayland': False,
                'container': None,
            }
            with (
                patch.dict(os.environ, {'XAUTHORITY': ''}),
                patch('computer_artist.environment_service.subprocess.run'),
            ):
                manager = Manager(config)
            app = manager.handle(
                {'op': 'exec', 'argv': ['sh', '-c', 'echo ready; exit 3'], 'cwd': folder}
            )['app']
            self.assertEqual((app['id'], app['where']), ('a1', 'host'))
            until = time.monotonic() + 5
            while manager.handle({'op': 'app', 'app': 'a1'})['app']['alive']:
                self.assertLess(time.monotonic(), until)
                time.sleep(0.02)
            record = manager.handle({'op': 'status'})['applications'][0]
            self.assertEqual(record['returncode'], 3)
            self.assertIn('ready', Path(record['log']).read_text())
            with self.assertRaises(ValueError):
                manager.handle({'op': 'exec', 'argv': ['bad\0arg']})


class AccessibilityTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / 'state/logs/apps').mkdir(parents=True)
        (self.root / 'runtime/shared').mkdir(parents=True)
        self.config = {
            'name': 'web',
            'runtime': str(self.root / 'runtime'),
            'state': str(self.root / 'state'),
            'width': 800,
            'height': 600,
            'xwayland': False,
            'container': None,
        }
        self.binary = self.root / 'at-spi2-registryd'
        self.binary.write_text('')

    def start(self, paths, popen=None):
        from computer_artist.environment_service import Manager

        popen = popen or MagicMock()
        with (
            patch.dict(os.environ, {'XAUTHORITY': ''}),
            patch('computer_artist.environment_service.REGISTRY_PATHS', paths),
            patch('computer_artist.environment_service.subprocess.run'),
            patch('computer_artist.environment_service.subprocess.Popen', popen),
        ):
            return Manager(self.config), popen

    def test_close_terminates_the_registry_and_kills_it_if_it_ignores_terminate(self):
        manager, popen = self.start((str(self.binary),))
        process = popen.return_value
        manager.close()
        process.terminate.assert_called_once()
        process.wait.assert_called_once_with(2)
        process.kill.assert_not_called()
        process.wait.side_effect = subprocess.TimeoutExpired('at-spi2-registryd', 2)
        manager.close()
        process.kill.assert_called_once()


if __name__ == '__main__':
    unittest.main()
