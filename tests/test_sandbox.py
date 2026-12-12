"""Portable sbx CLI contract tests. Never contact a VM, a daemon or the desktop."""

import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from computer_artist import cli, sandbox


class SandboxTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(
            patch.dict(os.environ, CA_ENVIRONMENTS_DIR=temp.name, CA_ENVIRONMENT_BACKEND='box')
        )
        self.enterContext(patch.object(sandbox.box, 'dispatch', side_effect=AssertionError))
        self.run_process = self.enterContext(patch.object(subprocess, 'run', side_effect=self.fake))
        self.enterContext(patch.object(sandbox, 'context', return_value=b'archive'))
        self.calls = []
        self.vm = None
        self.status = 'stopped'
        self.desktop = ''
        self.app_ok = True
        self.stream_code = 0

    def fake(self, command, **options):
        self.assertEqual(command[:2], ['sbx', '--no-input'])
        self.assertNotIn('--cloud', command)
        self.calls.append(command[2:])
        verb, *args = command[2:]
        output = ''
        if verb == 'version':
            output = 'sbx 0.56.0'
        elif verb == 'diagnose':
            output = '{"checks":[{"id":"daemon","status":"pass"}]}'
        elif verb == 'ls':
            rows = [{'name': 'unrelated', 'status': 'running'}]
            if self.vm:
                rows.append({'name': self.vm, 'status': self.status})
            output = json.dumps(rows)
        elif verb == 'create':
            self.vm = args[1]
            self.assertEqual(
                args, ['--name', self.vm, '--skills', 'off', '--static-mcp', 'none', 'shell']
            )
        elif verb == 'run':
            self.assertEqual(args, ['--detach', '--no-progress', '--name', self.vm])
            self.status = 'running'
        elif verb == 'stop':
            self.assertEqual(args, [self.vm])
            self.status, self.desktop = 'stopped', 'exited' if self.desktop else ''
        elif verb == 'rm':
            self.assertEqual(args, ['--force', self.vm])
            self.assertEqual(self.status, 'stopped')
            self.vm = None
        elif verb == 'exec':
            self.assertEqual(self.status, 'running')
            self.assertEqual(args[0], '--no-progress')
            pos = args.index(self.vm)
            self.assertEqual(args[pos + 1], 'docker')
            docker = args[pos + 2 :]
            if docker[0] == 'ps':
                output = self.desktop
            elif docker[0] == 'build':
                self.assertEqual(args[1], '-i')
                self.assertEqual(options['input'], b'archive')
                self.assertEqual(docker[-3:], ['-f', sandbox.CONTAINERFILE, '-'])
            elif docker[0] == 'run':
                for flag in ('--privileged', '--gpus', '-v', '--mount', '--device'):
                    self.assertNotIn(flag, docker)
                self.assertEqual(docker[-2:], [sandbox.IMAGE, 'demo'])
                self.desktop = 'running'
            elif docker[0] == 'start':
                self.desktop = 'running'
            elif docker[0] == 'exec':
                if not options['capture_output']:
                    return subprocess.CompletedProcess(command, self.stream_code)
                if docker[3:5] == ['env', 'exec']:
                    output = json.dumps({'ok': self.app_ok})
                else:
                    self.assertEqual(
                        docker[1:], ['ca-desktop', 'ca', '--environment', 'demo', 'windows']
                    )
                    output = '{"ok": true, "windows": []}'
            else:
                self.fail(docker)
        else:
            self.fail(command)
        return subprocess.CompletedProcess(command, 0, output.encode(), b'')

    def invoke(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = cli.main(['env', 'sbx', *args])
        self.assertEqual(status, code, (out.getvalue(), err.getvalue()))
        return json.loads(err.getvalue() or out.getvalue() or '{}')

    def test_failed_diagnostics_preserve_hints_without_inventory(self):
        report = {
            'checks': [{'id': 'authentication', 'status': 'fail', 'hint': 'sbx login'}],
            'summary': {'fail': 1},
        }
        self.run_process.side_effect = [
            subprocess.CompletedProcess([], 0, b'sbx 0.56.0', b''),
            subprocess.CompletedProcess([], 1, json.dumps(report).encode(), b''),
        ]
        result = self.invoke('doctor', code=1)
        self.assertFalse(result['ok'])
        self.assertEqual(result['checks'], report['checks'])

    def test_create_build_reuse_stop_and_remove(self):
        self.assertIn('daemon', self.invoke('doctor')['checks'][0]['id'])
        vm = self.invoke('create', 'demo')['sandbox']
        self.assertEqual(
            self.invoke('list')['environments'],
            [{'name': 'demo', 'sandbox': vm, 'vm_state': 'stopped'}],
        )
        self.invoke('create', 'demo', code=1)
        self.assertTrue(self.invoke('start', 'demo')['running'])
        self.assertTrue(self.invoke('doctor', 'demo')['running'])
        self.assertTrue(self.invoke('start', 'demo')['running'])
        self.invoke('remove', 'demo', '--yes', code=1)
        self.invoke('stop', 'demo')
        self.invoke('start', 'demo')
        self.assertEqual(sum('build' in c for c in self.calls), 1)
        self.assertEqual(sum('start' in c for c in self.calls), 1)
        self.invoke('stop', 'demo')
        self.invoke('remove', 'demo', code=1)
        self.assertTrue(self.invoke('remove', 'demo', '--yes')['removed'])
        self.assertFalse(self.invoke('list')['environments'])

    def test_stopped_commands_never_wake_sandbox_or_route_to_host(self):
        self.invoke('create', 'demo')
        self.assertFalse(self.invoke('status', 'demo')['running'])
        self.assertFalse(self.invoke('doctor', 'demo')['running'])
        for args in (
            ('ca', 'demo', 'windows'),
            ('exec', 'demo', 'kwrite'),
            ('read', 'demo', '/tmp/a'),
        ):
            self.assertIn('stopped', self.invoke(*args, code=1)['error'])
        self.status = 'starting'
        self.invoke('remove', 'demo', '--yes', code=1)
        self.assertFalse(any(c[0] in ('exec', 'run', 'rm') for c in self.calls))

    def test_app_and_program_preserve_arguments_stdin_and_failure(self):
        self.invoke('create', 'demo')
        self.invoke('start', 'demo')
        self.invoke('exec', 'demo', '--name', 'editor', '--', 'kwrite', 'a b')
        self.assertEqual(
            self.calls[-1][-8:], ['env', 'exec', 'demo', '--name', 'editor', '--', 'kwrite', 'a b']
        )
        self.app_ok = False
        self.assertFalse(self.invoke('exec', 'demo', '--', 'false', code=1)['ok'])
        self.assertEqual(self.calls[-1][-3:], ['demo', '--', 'false'])
        self.invoke('exec', 'demo', '--on-host', '--', 'kwrite', code=1)
        self.stream_code = 23
        with patch('sys.stdin', io.StringIO('print(1)')):
            self.invoke('ca', 'demo', 'execute', '--window', 'editor', code=23)
        self.assertEqual(
            self.calls[-1],
            [
                'exec',
                '--no-progress',
                '-i',
                self.vm,
                'docker',
                'exec',
                '-i',
                'ca-desktop',
                'ca',
                '--environment',
                'demo',
                'execute',
                '--window',
                'editor',
            ],
        )
        self.stream_code = 0
        self.invoke('read', 'demo', '/tmp/a b')
        self.assertEqual(self.calls[-1][-5:], ['exec', 'ca-desktop', 'cat', '--', '/tmp/a b'])

    def test_build_failure_stops_only_newly_started_vm_and_preserves_record(self):
        self.invoke('create', 'demo')
        with patch.object(sandbox, 'context', side_effect=RuntimeError('build context missing')):
            self.assertIn('context missing', self.invoke('start', 'demo', code=1)['error'])
            self.assertEqual(self.calls[-1], ['stop', self.vm])
            self.status = 'running'
            self.invoke('start', 'demo', code=1)
            self.assertEqual(self.status, 'running')
        self.assertEqual(sandbox.lookup('demo'), self.vm)

    def test_bad_plugin_response_and_cleanup_failure_both_reach_caller(self):
        self.invoke('create', 'demo')

        def fail(command, **options):
            if command[-1] == 'windows':
                return subprocess.CompletedProcess(command, 0, b'{"ok":true}', b'')
            if 'logs' in command:
                return subprocess.CompletedProcess(command, 0, b'box log', b'')
            if command[2] == 'stop':
                return subprocess.CompletedProcess(command, 1, b'', b'cannot stop VM')
            return self.fake(command, **options)

        self.run_process.side_effect = fail
        with patch.object(sandbox.time, 'monotonic', side_effect=[0, 61]):
            error = self.invoke('start', 'demo', code=1)['error']
        self.assertIn('window list', error)
        self.assertIn('cannot stop VM', error)
        self.assertEqual(sandbox.lookup('demo'), self.vm)

    def test_remove_preserves_mapping_after_cli_error_and_never_adopts_another_vm(self):
        self.invoke('create', 'demo')

        def fail(command, **options):
            if command[2] == 'rm':
                return subprocess.CompletedProcess(command, 1, b'', b'busy')
            return self.fake(command, **options)

        self.run_process.side_effect = fail
        self.assertIn('busy', self.invoke('remove', 'demo', '--yes', code=1)['error'])
        self.assertEqual(sandbox.lookup('demo'), self.vm)
        self.vm = 'somebody-else'
        self.assertIn('missing', self.invoke('start', 'demo', code=1)['error'])
        self.invoke('remove', 'demo', '--yes')
        self.assertEqual(self.vm, 'somebody-else')

    def test_missing_cli_unrecognized_inventory_and_unmanaged_names_fail_closed(self):
        self.invoke('remove', 'unrelated', '--yes', code=1)
        self.invoke('create', '../bad', code=1)
        self.run_process.assert_not_called()
        self.run_process.side_effect = FileNotFoundError()
        self.assertIn('sbx login', self.invoke('doctor', code=1)['error'])
        self.run_process.side_effect = subprocess.TimeoutExpired('sbx', 60)
        self.assertIn('timed out', self.invoke('list', code=1)['error'])
        self.run_process.side_effect = None
        self.run_process.return_value = subprocess.CompletedProcess([], 0, b'{"sandboxes":[]}', b'')
        self.assertIn('array', self.invoke('list', code=1)['error'])


class SourceTests(unittest.TestCase):
    def test_archive_contains_executable_box_sources_only(self):
        with tarfile.open(fileobj=io.BytesIO(sandbox.context())) as archive:
            names = archive.getnames()
            for item in ('ca', 'scripts/build-plugin.sh'):
                self.assertTrue(archive.getmember(item).mode & 0o111)
            for item in (
                sandbox.CONTAINERFILE,
                'plugin/CMakeLists.txt',
                'computer_artist/box_service.py',
            ):
                self.assertIn(item, names)
            roots = {Path(p).parts[0] for p in names}
            self.assertEqual(
                roots,
                {
                    'ca',
                    '.dockerignore',
                    'pyproject.toml',
                    'plugin',
                    'computer_artist',
                    'scripts',
                    'containers',
                },
            )


if __name__ == '__main__':
    unittest.main()
