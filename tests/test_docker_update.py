"""Exercise update orchestration without Docker or application data."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import SimpleTestCase


class DockerUpdateTests(SimpleTestCase):
    def run_update(self, *, fail='', container='existing-web', options=(), wait_supported=True, response='\n'):
        with TemporaryDirectory(prefix='jobcrm-update-') as directory:
            root = Path(directory)
            fake_docker = root / 'docker'
            fake_docker.write_text(f'#!{sys.executable}\n' + '''
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ['UPDATE_TEST_LOG']).open('a') as stream:
    stream.write(json.dumps({'args': args, 'cwd': os.getcwd()}) + '\\n')
if args and args[0] == 'compose':
    if '--project-directory' in args:
        args = args[5:]
        if len(args) >= 2 and args[0] == '-f' and args[1].endswith('compose.build.yaml'):
            args = args[2:]
        if args[:2] == ['-p', 'custom project']:
            args = args[2:]
    if args == ['config', '--quiet'] and os.environ['UPDATE_TEST_FAIL'] == 'config':
        sys.exit(19)
    if args == ['up', '--help']:
        print('--wait --wait-timeout' if os.environ['UPDATE_TEST_WAIT'] == 'yes' else '')
    if args == ['ps', '--all', '--quiet', 'web']:
        print(os.environ['UPDATE_TEST_CONTAINER'])
    failure = os.environ['UPDATE_TEST_FAIL']
    if ((failure == 'backup' and 'backup' in args)
        or (failure == 'image_pull' and args[:1] == ['pull'])
        or (failure == 'build' and args[:1] == ['build'])
        or (failure == 'migrate' and 'migrate' in args)
        or (failure == 'health' and '--wait' in args)):
        sys.exit(19)
elif args[:1] == ['inspect']:
    print('sha256:old-image')
elif args[:2] == ['image', 'rm'] and os.environ['UPDATE_TEST_FAIL'] == 'cleanup':
    sys.exit(19)
''')
            fake_docker.chmod(0o755)
            fake_git = root / 'git'
            fake_git.write_text(f'#!{sys.executable}\n' + '''
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ['UPDATE_TEST_LOG']).open('a') as stream:
    stream.write(json.dumps({'args': ['git', *args], 'cwd': os.getcwd()}) + '\\n')
failure = os.environ['UPDATE_TEST_FAIL']
if ((failure == 'detached' and args[:1] == ['symbolic-ref'])
    or (failure == 'upstream' and args[:1] == ['rev-parse'])
    or (failure == 'pull' and args[:1] == ['pull'])
    or (failure == 'status' and args[:1] == ['status'])):
    sys.exit(19)
if failure == 'dirty' and args[:1] == ['status']:
    print(' M jobs/views.py')
if args[:1] == ['symbolic-ref'] and '--short' in args:
    print('main')
if args[:1] == ['config']:
    print('origin')
if args[:1] == ['fetch'] and failure == 'fetch':
    sys.exit(19)
if args[:1] == ['fetch'] and args[-1].startswith('b' * 7):
    sys.exit(1)
if args[:1] == ['rev-parse'] and '--end-of-options' in args:
    if not args[-1].startswith('a' * 7):
        sys.exit(1)
    print('a' * 40)
if args[:1] == ['switch'] and failure == 'checkout':
    sys.exit(19)
''')
            fake_git.chmod(0o755)
            log = root / 'calls.jsonl'
            result = subprocess.run(
                ['bash', str(settings.BASE_DIR / 'scripts/update-docker.sh'), *options],
                cwd=root,
                env={
                    **os.environ, 'PATH': str(root) + os.pathsep + os.environ.get('PATH', ''),
                    'UPDATE_TEST_LOG': str(log), 'UPDATE_TEST_FAIL': fail,
                    'UPDATE_TEST_CONTAINER': container,
                    'UPDATE_TEST_WAIT': 'yes' if wait_supported else 'no',
                },
                input=response, capture_output=True, text=True, timeout=10,
            )
            calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            return result, calls

    def test_success_preserves_volumes_and_uses_same_project(self):
        result, calls = self.run_update(options=('-p', 'custom project'))
        self.assertEqual(result.returncode, 0, result.stderr)
        pull = next(i for i, c in enumerate(calls) if c['args'][:2] == ['git', 'pull'])
        self.assertEqual(calls[pull]['args'], ['git', 'pull', '--ff-only', '--no-rebase', '--no-autostash'])
        stop_index = next(i for i, c in enumerate(calls) if 'stop' in c['args'])
        self.assertLess(pull, stop_index)
        commands = []
        for call in calls:
            self.assertEqual(call['cwd'], str(settings.BASE_DIR))
            args = call['args']
            if args[0] == 'compose' and args[1:] != ['version']:
                self.assertEqual(args[:7], [
                    'compose', '--project-directory', str(settings.BASE_DIR),
                    '-f', str(settings.BASE_DIR / 'compose.yaml'), '-p', 'custom project',
                ])
                commands.append(args[7:])
        stop = commands.index(['stop'])
        backup = next(i for i, cmd in enumerate(commands) if 'backup' in cmd)
        pull_image = commands.index(['pull', 'web'])
        migrate = next(i for i, cmd in enumerate(commands) if 'migrate' in cmd)
        start = next(i for i, cmd in enumerate(commands) if '--wait' in cmd)
        self.assertLess(stop, backup)
        self.assertLess(backup, pull_image)
        self.assertLess(pull_image, migrate)
        self.assertLess(migrate, start)
        self.assertFalse(any(cmd[:1] == ['build'] for cmd in commands))
        self.assertIn('--writers-stopped', commands[backup])
        self.assertTrue(commands[backup][-1].startswith('/app/backups/before-update-'))
        self.assertIn('--no-build', commands[start])
        self.assertEqual(commands[start][-2:], ['web', 'notifications'])
        self.assertFalse(any('down' in cmd or 'prune' in cmd for cmd in commands))
        self.assertTrue(any(c['args'][:3] == ['image', 'tag', 'sha256:old-image'] for c in calls))
        tag = next(c['args'][-1] for c in calls if c['args'][:2] == ['image', 'tag'])
        removal = [c['args'] for c in calls if c['args'][:2] == ['image', 'rm']]
        self.assertEqual(removal, [['image', 'rm', tag]])
        start_index = next(i for i, c in enumerate(calls) if '--wait' in c['args'])
        removal_index = next(i for i, c in enumerate(calls) if c['args'][:2] == ['image', 'rm'])
        self.assertLess(start_index, removal_index)
        self.assertIn('Removed previous image tag:', result.stdout)
        self.assertNotIn('Previous image retained as:', result.stdout)
        self.assertIn('Update complete', result.stdout)

    def test_build_flag_uses_build_override_and_builds_locally(self):
        result, calls = self.run_update(options=('--build', '-p', 'custom project'))
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = []
        for call in calls:
            args = call['args']
            if args[0] == 'compose' and args[1:] != ['version']:
                self.assertEqual(args[:9], [
                    'compose', '--project-directory', str(settings.BASE_DIR),
                    '-f', str(settings.BASE_DIR / 'compose.yaml'),
                    '-f', str(settings.BASE_DIR / 'compose.build.yaml'),
                    '-p', 'custom project',
                ])
                commands.append(args[9:])
        self.assertIn(['build', '--pull', 'web'], commands)
        self.assertNotIn(['pull', 'web'], commands)

    def test_failed_step_prevents_later_steps(self):
        for phase, options in [
            ('config', ()), ('backup', ()), ('image_pull', ()),
            ('build', ('--build',)), ('migrate', ()), ('health', ()),
        ]:
            with self.subTest(phase=phase):
                result, calls = self.run_update(fail=phase, options=options)
                self.assertEqual(result.returncode, 19, result.stderr)
                self.assertIn('Update failed during', result.stderr)
                self.assertNotIn('Update complete', result.stdout)
                args = [call['args'] for call in calls]
                self.assertFalse(any(cmd[:2] == ['image', 'rm'] for cmd in args))
                if phase == 'config':
                    self.assertFalse(any('stop' in cmd for cmd in args))
                if phase in ['config', 'backup']:
                    self.assertFalse(any(cmd[:1] == ['compose'] and ('pull' in cmd or 'build' in cmd) for cmd in args))
                if phase in ['config', 'backup', 'image_pull', 'build']:
                    self.assertFalse(any('migrate' in cmd for cmd in args))
                if phase != 'health':
                    self.assertFalse(any('--wait' in cmd for cmd in args))

    def test_cleanup_failure_leaves_successful_update_running(self):
        result, calls = self.run_update(fail='cleanup')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Update complete', result.stdout)
        self.assertIn('Previous image retained as:', result.stdout)
        self.assertIn('Warning: update succeeded', result.stderr)
        self.assertNotIn('Update failed', result.stderr)
        removal_index = next(i for i, c in enumerate(calls) if c['args'][:2] == ['image', 'rm'])
        self.assertFalse(any('stop' in c['args'] for c in calls[removal_index + 1:]))

    def test_wrong_project_or_old_compose_does_not_stop_anything(self):
        for container, supported in [('', True), ('one\ntwo', True), ('existing-web', False)]:
            with self.subTest(container=container, supported=supported):
                result, calls = self.run_update(container=container, wait_supported=supported)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any('stop' in call['args'] for call in calls))
                self.assertFalse(any('tag' in call['args'] for call in calls))

    def test_help_does_not_call_docker(self):
        result, calls = self.run_update(options=('--help',))
        self.assertEqual(result.returncode, 0)
        self.assertIn('Usage:', result.stdout)
        self.assertEqual(calls, [])

    def test_no_skips_git_and_deploys_current_checkout(self):
        for answer in ['n', 'N', 'no', 'No', '']:
            response = 'n\n' + answer + '\n'
            with self.subTest(response=response):
                result, calls = self.run_update(response=response, fail='dirty')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(any(call['args'][0] == 'git' for call in calls))
                self.assertTrue(any('--wait' in call['args'] for call in calls))
                self.assertIn('deploying the current checkout', result.stdout)

    def test_explicit_yes_downloads(self):
        result, calls = self.run_update(response='Y\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(call['args'][:2] == ['git', 'pull'] for call in calls))

    def test_invalid_answer_reprompts(self):
        result, calls = self.run_update(response='maybe\nn\ninvalid\nn\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Please enter Y or N', result.stdout)
        self.assertFalse(any(call['args'][0] == 'git' for call in calls))

    def test_eof_cancels_without_changing_deployment(self):
        result, calls = self.run_update(response='')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Update cancelled', result.stderr)
        self.assertEqual(calls, [])

    def test_git_failure_does_not_change_deployment(self):
        for phase in ['detached', 'upstream', 'status', 'dirty', 'pull']:
            with self.subTest(phase=phase):
                result, calls = self.run_update(fail=phase)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(call['args'][0] != 'git' for call in calls))
                if phase != 'pull':
                    self.assertFalse(any(call['args'][:2] == ['git', 'pull'] for call in calls))
                if phase == 'dirty':
                    self.assertIn('Commit or stash tracked changes', result.stderr)
                else:
                    self.assertIn('Update failed during Git update', result.stderr)

    def test_older_version_fetches_validates_and_checks_out_before_docker(self):
        for commit in ('a' * 40, 'a' * 7, 'A' * 40):
            with self.subTest(commit=commit):
                result, calls = self.run_update(response=f'n\ny\n{commit}\n')
                self.assertEqual(result.returncode, 0, result.stderr)
                args = [call['args'] for call in calls]
                self.assertIn(['git', 'fetch', '--tags', '--', 'origin'], args)
                self.assertIn(['git', 'rev-parse', '--verify', '--end-of-options', commit.lower() + '^{commit}'], args)
                switch = args.index(['git', 'switch', '--detach', 'a' * 40])
                first_docker = next(index for index, command in enumerate(args) if command[0] != 'git')
                self.assertLess(switch, first_docker)
                self.assertFalse(any(command[:2] == ['git', 'pull'] for command in args))
                self.assertIn('Selected commit:', result.stdout)
                self.assertIn('Update complete', result.stdout)

    def test_invalid_and_missing_commit_reprompt_without_checkout(self):
        result, calls = self.run_update(response='n\ny\n--help\nHEAD\n123\n' + 'b' * 40 + '\n' + 'a' * 40 + '\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count('Git commit ID ('), 5)
        self.assertIn('Commit could not be downloaded', result.stderr)
        args = [call['args'] for call in calls]
        self.assertIn(['git', 'fetch', '--', 'origin', 'b' * 40], args)
        self.assertEqual([cmd for cmd in args if cmd[:2] == ['git', 'switch']], [['git', 'switch', '--detach', 'a' * 40]])
        self.assertFalse(any('--help^{commit}' in cmd or 'HEAD^{commit}' in cmd for cmd in args))

    def test_older_selection_failures_leave_services_untouched(self):
        for failure in ('dirty', 'fetch', 'checkout'):
            result, calls = self.run_update(response='n\ny\n' + 'a' * 40 + '\n', fail=failure)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(any(call['args'][0] != 'git' for call in calls))
        for response in ('n\n', 'n\ny\n', 'n\ny\n' + 'b' * 40 + '\n'):
            result, calls = self.run_update(response=response)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Update cancelled', result.stderr)
            self.assertFalse(any(call['args'][0] != 'git' for call in calls))

    def test_real_git_downloads_old_commit_and_builds_its_files(self):
        """Only temporary repositories are changed; Docker is a harmless stub."""
        with TemporaryDirectory(prefix='jobcrm-real-git-') as directory:
            root = Path(directory)
            source, remote, checkout = root / 'source', root / 'remote.git', root / 'checkout'
            source.mkdir()
            git = shutil.which('git')

            def run_git(*args, cwd=source):
                return subprocess.run([git, *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()

            run_git('init', '--initial-branch=main')
            run_git('config', 'user.name', 'Update Test')
            run_git('config', 'user.email', 'update@example.test')
            run_git('config', 'commit.gpgsign', 'false')
            (source / 'scripts').mkdir()
            script = source / 'scripts/update-docker.sh'
            script.write_text('#!/usr/bin/env bash\nprintf "old script on disk\\n"\n')
            (source / 'compose.yaml').write_text('services: {}\n')
            (source / 'release.txt').write_text('old release')
            run_git('add', '.')
            run_git('commit', '-m', 'Old release')
            old_commit = run_git('rev-parse', 'HEAD')
            script.write_text((settings.BASE_DIR / 'scripts/update-docker.sh').read_text())
            (source / 'release.txt').write_text('new release')
            run_git('add', '.')
            run_git('commit', '-m', 'New release with update helper')
            latest_commit = run_git('rev-parse', 'HEAD')
            run_git('clone', '--bare', str(source), str(remote))
            # A shallow file:// clone initially has only the latest commit.
            run_git('clone', '--depth=1', remote.as_uri(), str(checkout))
            tools_dir = root / 'bin'
            tools_dir.mkdir()
            build_log = root / 'built-release.txt'
            docker = tools_dir / 'docker'
            docker.write_text(f'#!{sys.executable}\n' + '''
import os, sys
from pathlib import Path
args = sys.argv[1:]
if args[:1] == ['inspect']:
    print('sha256:old-running-image')
if '--help' in args:
    print('--wait --wait-timeout')
if '--quiet' in args and 'ps' in args:
    print('existing-web')
if 'build' in args:
    Path(os.environ['BUILD_RELEASE_LOG']).write_text(Path('release.txt').read_text())
    sys.exit(19)
''')
            docker.chmod(0o755)
            result = subprocess.run(['bash', str(checkout / 'scripts/update-docker.sh')],
                cwd=root, env={**os.environ, 'PATH': str(tools_dir) + os.pathsep + os.environ.get('PATH', ''),
                    'BUILD_RELEASE_LOG': str(build_log)},
                input='n\ny\n' + 'b' * 40 + '\n' + old_commit[:10] + '\n',
                capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 19, result.stderr)
            self.assertEqual(build_log.read_text(), 'old release')
            self.assertEqual(run_git('rev-parse', 'HEAD', cwd=checkout), old_commit)
            self.assertEqual(run_git('rev-parse', 'main', cwd=checkout), latest_commit)
            self.assertEqual(result.stdout.count('Git commit ID ('), 2)
            self.assertIn('Update failed during image build', result.stderr)
