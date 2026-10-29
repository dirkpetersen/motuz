"""
Code changes for the install without docker (bin/systemd): sudo prefixes that the one
sudoers rule allows, the home directory from NSS, the broker/PAM/login-helper settings,
login refusals, the node check before jobs, and Traefik's flags from docker-compose.yml.
"""
import importlib.util
import json
import os
import pwd
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from flask import Flask

from api.exceptions import HTTP_401_UNAUTHORIZED
from api.managers import auth_manager
from api.utils import abstract_connection, local_connection, local_credentials, node_check
from api.utils.abstract_connection import sudo_as

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
BACKEND = os.path.join(REPO, 'src', 'backend')


class TestSudoPrefix(unittest.TestCase):

    def test_preserves_exactly_the_given_variables(self):
        with mock.patch.dict(os.environ, {'LANG': 'C.UTF-8', 'MOTUZ_FLASK_SECRET_KEY': 'secret',
                                          'MOTUZ_DATABASE_PASSWORD': 'pw', 'HOME': '/root'}):
            os.environ.pop('LC_ALL', None)
            os.environ.pop('TZ', None)
            command = sudo_as('alice', {'RCLONE_CONFIG_SRC_TYPE': 's3', 'RCLONE_CONFIG_SRC_SECRET_ACCESS_KEY': 'k'})
        self.assertEqual(command, ['sudo', '-n', '--preserve-env=LANG,RCLONE_CONFIG_SRC_SECRET_ACCESS_KEY,RCLONE_CONFIG_SRC_TYPE',
                                   '-u', 'alice'])

    def test_no_variables(self):
        with mock.patch.object(abstract_connection, '_INHERITED_VARIABLES', ('PATH',)):
            self.assertEqual(sudo_as('bob'), ['sudo', '-n', '-u', 'bob'])

    def test_extra_env_of_a_remote_worker_is_preserved(self):
        # the remote worker gives rclone its proxy and CA bundle as extra_env
        from api.utils.rclone_connection import RcloneConnection
        connection = RcloneConnection()
        pushed = {}
        with mock.patch.object(connection._copy_job_queue, 'push',
                               side_effect=lambda command, env, job_id, **_: pushed.update(command=command, env=env)):
            connection.copy_with_credentials({}, src_resource_path='/a', src_local=True, dst_resource_path='/b',
                                             dst_local=True, user='alice', copy_links=False, job_id=1,
                                             extra_env={'HTTPS_PROXY': 'http://proxy:3128', 'SSL_CERT_FILE': '/etc/motuz-worker/ca.pem'})
        preserve = [c for c in pushed['command'] if c.startswith('--preserve-env=')][0]
        self.assertIn('HTTPS_PROXY', preserve.split('=', 1)[1].split(','))
        self.assertIn('SSL_CERT_FILE', preserve.split('=', 1)[1].split(','))
        self.assertEqual(pushed['env']['HTTPS_PROXY'], 'http://proxy:3128')

    def test_never_minus_E(self):
        # sudo-rs (Ubuntu 26.04's sudo) ignores -E; -E would also pass everything
        self.assertNotIn('-E', sudo_as('alice', {'RCLONE_CONFIG_CURRENT_TYPE': 'local'}))


class TestAbsoluteCommands(unittest.TestCase):
    """The sudoers rule allows /var/lib/motuz-runas/rclone, /usr/bin/ls, /usr/bin/mkdir, /usr/bin/env"""

    def test_ls_and_mkdir(self):
        with mock.patch.object(local_connection, 'check_output', return_value=b'') as run:
            local_connection._ls_with_impersonation('/data', 'alice')
            local_connection._mkdir_with_impersonation('/data/new', 'alice')
        ls, mkdir = run.call_args_list[0][0][0], run.call_args_list[1][0][0]
        self.assertEqual(ls[:5], ['sudo', '-n', '-u', 'alice', '/usr/bin/ls'])
        self.assertEqual(mkdir[:5], ['sudo', '-n', '-u', 'alice', '/usr/bin/mkdir'])
        self.assertEqual(ls[-2:], ['--', '/data'])

    def test_every_sudo_command_is_allowed(self):
        allowed = {'/var/lib/motuz-runas/rclone', '/usr/bin/ls', '/usr/bin/mkdir', '/usr/bin/env'}
        source = ''
        for name in ('local_connection.py', 'rclone_connection.py', 'local_credentials.py', 'file_view.py'):
            with open(os.path.join(BACKEND, 'api', 'utils', name)) as f:
                source += f.read()
        self.assertNotIn("'-i'", source) # no login shells
        self.assertNotIn("'-E'", source)
        self.assertEqual({local_connection.LS, local_connection.MKDIR, local_connection.ENV}, allowed - {'/var/lib/motuz-runas/rclone'})
        from api.utils import rclone_connection
        # unset (Docker, EC2 workers): root's copy; the systemd units name the account's
        self.assertEqual(rclone_connection.RCLONE, '/usr/local/bin/rclone')
        self.assertIn('/var/lib/motuz-runas/rclone', rclone_connection.RCLONE_PATHS)

    def test_rclone_path(self):
        from api.utils import rclone_connection
        self.assertEqual(rclone_connection.rclone_path({}), '/usr/local/bin/rclone')
        self.assertEqual(rclone_connection.rclone_path({'MOTUZ_RCLONE': ''}), '/usr/local/bin/rclone')
        self.assertEqual(rclone_connection.rclone_path({'MOTUZ_RCLONE': '/var/lib/motuz-runas/rclone'}), '/var/lib/motuz-runas/rclone')
        for value in ('/tmp/rclone', 'rclone', '/var/lib/motuz-runas/../motuz-runas/rclone', '/usr/bin/env'):
            with self.assertRaises(abstract_connection.RcloneException):
                rclone_connection.rclone_path({'MOTUZ_RCLONE': value})

    def test_the_account_tools_are_named_alike_everywhere(self):
        """_lib.sh TOOLS_DIR, the sudoers rule, the units and MOTUZ_RCLONE are one path"""
        out = bash_lib('printf %s "$TOOLS_DIR"')
        self.assertEqual(out.stdout, '/var/lib/motuz-runas')

        def read(*path):
            with open(os.path.join(REPO, *path)) as f:
                return f.read()
        install_sh = read('bin', 'systemd', 'install.sh')
        self.assertIn('NOPASSWD:SETENV: $TOOLS_DIR/rclone, /usr/bin/ls, /usr/bin/mkdir, /usr/bin/env\n', install_sh)
        self.assertIn('NOPASSWD:SETENV: $TOOLS_DIR/rclone\n', install_sh)
        self.assertNotIn('/usr/local/bin/rclone,', install_sh)
        for unit in ('motuz-app.service', 'motuz-celery.service'):
            self.assertIn('\nEnvironment=MOTUZ_RCLONE=/var/lib/motuz-runas/rclone\n', read('deployment', 'systemd', 'user', unit))
        # Traefik and uv: only the account runs them, so they stay in its (closed) home
        self.assertIn('\nExecStart=%h/.local/bin/traefik $TRAEFIK_ARGS\n', read('deployment', 'systemd', 'user', 'motuz-traefik.service'))
        self.assertEqual(bash_lib('motuz_paths /var/lib/motuz; printf %s "$ACCOUNT_BIN"').stdout, '/var/lib/motuz/.local/bin')
        self.assertIn('\nMOTUZ_RCLONE=/var/lib/motuz-runas/rclone\n', read('src', 'worker', 'worker.env.example'))
        self.assertIn('"$ACCOUNT_BIN/uv" pip install', read('bin', 'systemd', 'deploy.sh'))

    def test_rclone_is_never_looked_up_in_path(self):
        # The systemd install's rclone is not in PATH: always rclone_connection.RCLONE
        pattern = re.compile(r'''\[\s*['"]rclone['"]|['"]rclone (--|version|reveal|obscure)''')
        for root in (os.path.join(BACKEND, 'api'), os.path.join(REPO, 'src', 'worker')):
            for directory, _, names in os.walk(root):
                for name in names:
                    if name.endswith('.py'):
                        with open(os.path.join(directory, name)) as f:
                            for number, line in enumerate(f, 1):
                                self.assertIsNone(pattern.search(line.split('#', 1)[0]), '{}:{}: {}'.format(name, number, line))

    def test_root_never_runs_the_account_tools(self):
        # The account can replace them: root running one would hand it root
        for name in ('install.sh', '_system_services.sh', 'uninstall.sh', 'worker_once.sh', 'bootstrap.sh'):
            for line in read_script(name).splitlines():
                code = line.split('#', 1)[0]
                if 'NOPASSWD:SETENV:' in code or 'MOTUZ_RCLONE' in code or 'runuser -u "$ACCOUNT"' in code:
                    continue
                self.assertNotRegex(code, r'(^|[\s;&|(])"?\$TOOLS_DIR/', '{}: {}'.format(name, line))
                self.assertNotRegex(code, r'/var/lib/motuz-runas/', '{}: {}'.format(name, line))
                self.assertNotRegex(code, r'ACCOUNT_BIN|\.local/bin', '{}: {}'.format(name, line))


class TestSignalMask(unittest.TestCase):
    """uWSGI blocks signals in its worker threads; sudo-rs keeps an inherited mask and hangs"""

    def in_blocking_thread(self, function):
        import signal
        import threading
        result = {}

        def run():
            signal.pthread_sigmask(signal.SIG_BLOCK, set(signal.Signals) - {signal.SIGKILL, signal.SIGSTOP})
            result['value'] = function()
            result['mask_after'] = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        thread = threading.Thread(target=run)
        thread.start()
        thread.join(30)
        return result

    @unittest.skipUnless(os.path.exists('/proc/self/status'), 'needs /proc')
    def test_children_start_with_no_blocked_signals(self):
        from api.utils import file_view
        command = ['grep', '^SigBlk:', '/proc/self/status']
        for name, function in (
                ('check_output', lambda: abstract_connection.check_output(command).decode()),
                ('run', lambda: abstract_connection.run(command, timeout=10).stdout.decode()),
                ('run_limited', lambda: file_view.run_limited(command, 10)[1].decode())):
            result = self.in_blocking_thread(function)
            self.assertEqual(result['value'].split()[-1], '0' * 16, name)
            self.assertGreater(len(result['mask_after']), 30, name) # the thread's own mask is restored


class TestHomeDirectory(unittest.TestCase):

    def test_from_the_user_database_without_a_shell(self):
        entry = pwd.struct_passwd(('alice', 'x', 1501, 1501, '', '/home/alice', '/bin/bash'))
        with mock.patch.object(local_connection.pwd, 'getpwnam', return_value=entry), \
                mock.patch.object(local_connection, 'check_output', side_effect=AssertionError('no subprocess')):
            self.assertEqual(local_connection._homepath_with_impersonation('alice'), '/home/alice')
            self.assertEqual(local_credentials.home_directory('alice'), '/home/alice')

    def test_unknown_user(self):
        with mock.patch.object(local_connection.pwd, 'getpwnam', side_effect=KeyError('nobody-here')):
            with self.assertRaises(local_credentials.LocalCredentialsError):
                local_credentials.home_directory('nobody-here')

    def test_root_home_is_refused_for_credentials(self):
        entry = pwd.struct_passwd(('x', 'x', 1600, 1600, '', '/', '/bin/sh'))
        with mock.patch.object(local_connection.pwd, 'getpwnam', return_value=entry):
            with self.assertRaises(local_credentials.LocalCredentialsError):
                local_credentials.home_directory('x')


def config_values(env):
    """Settings of api.config in a fresh interpreter with `env`"""
    base = {'MOTUZ_FLASK_SECRET_KEY': 'k', 'MOTUZ_DATABASE_PROTOCOL': 'postgresql', 'MOTUZ_DATABASE_USER': 'u',
            'MOTUZ_DATABASE_PASSWORD': 'p', 'MOTUZ_DATABASE_NAME': 'motuz', 'MOTUZ_DATABASE_HOST': '127.0.0.1:5432',
            'MOTUZ_DATA_KEYS': 'k1:' + 'A' * 43 + '=',
            'PATH': os.environ['PATH']}
    code = ('import json; from api.config import Config as C; print(json.dumps([C.CELERY_BROKER_URL, '
            'C.CELERY_BROKER_TRANSPORT_OPTIONS, C.PAM_SERVICE, C.AUTH_HELPER]))')
    out = subprocess.run([sys.executable, '-c', code], cwd=BACKEND, env=dict(base, **env), capture_output=True, text=True)
    return json.loads(out.stdout)


class TestSettings(unittest.TestCase):

    def test_defaults_are_the_docker_install(self):
        self.assertEqual(config_values({}), ['amqp://', {}, 'login', None])
        self.assertEqual(config_values({'MOTUZ_CELERY_BROKER_URL': '', 'MOTUZ_AUTH_HELPER': ' '}), ['amqp://', {}, 'login', None])

    def test_systemd_install(self):
        url = 'redis+socket://:pw@/run/user/999/motuz-redis/redis.sock'
        broker, options, service, helper = config_values({'MOTUZ_CELERY_BROKER_URL': url, 'MOTUZ_PAM_SERVICE': 'motuz',
                                                          'MOTUZ_AUTH_HELPER': '/run/motuz-auth.sock'})
        self.assertEqual((broker, service, helper), (url, 'motuz', '/run/motuz-auth.sock'))
        # a waiting task is not redelivered while long jobs keep the worker busy
        self.assertEqual(options, {'visibility_timeout': 30 * 24 * 3600})

    def test_celery_gets_the_broker(self):
        code = 'from api.application import celery; print(celery.conf.broker_url, celery.conf.broker_transport_options)'
        base = {'MOTUZ_FLASK_SECRET_KEY': 'k', 'MOTUZ_DATABASE_PROTOCOL': 'postgresql', 'MOTUZ_DATABASE_USER': 'u',
                'MOTUZ_DATABASE_PASSWORD': 'p', 'MOTUZ_DATABASE_NAME': 'motuz', 'MOTUZ_DATABASE_HOST': '127.0.0.1:5432',
            'MOTUZ_DATA_KEYS': 'k1:' + 'A' * 43 + '=',
                'PATH': os.environ['PATH'], 'MOTUZ_CELERY_BROKER_URL': 'redis+socket://:pw@/tmp/r.sock',
                'MOTUZ_CELERY_VISIBILITY_TIMEOUT': '7200'}
        out = subprocess.run([sys.executable, '-c', code], cwd=BACKEND, env=base, capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "redis+socket://:pw@/tmp/r.sock {'visibility_timeout': 7200}", out.stderr[-500:])


class TestLogin(unittest.TestCase):

    def setUp(self):
        self.app = Flask('login-test')
        self.app.config.update(JWT_SECRET_KEY='test-secret-of-at-least-32-bytes-for-hs256', PAM_SERVICE='motuz')
        from api.application import jwt
        jwt.init_app(self.app)

    def login(self, username, **config):
        self.app.config.update(config)
        with self.app.test_request_context():
            return auth_manager.login_user({'username': username, 'password': 'pw'})

    def test_pam_service_setting(self):
        pam = mock.MagicMock()
        pam.return_value.code = 0
        with mock.patch.object(auth_manager, 'pam', pam), \
                mock.patch.object(auth_manager, '_issue_tokens', return_value={}), \
                mock.patch.object(auth_manager, '_login_refused', return_value=None):
            self.login('alice', AUTH_HELPER=None)
        pam.return_value.authenticate.assert_called_once_with('alice', 'pw', service='motuz')

    def test_login_helper_instead_of_pam(self):
        pam = mock.MagicMock()
        with mock.patch.object(auth_manager, 'pam', pam), \
                mock.patch.object(auth_manager, '_issue_tokens', return_value={}), \
                mock.patch.object(auth_manager, '_login_refused', return_value=None), \
                mock.patch.object(auth_manager.auth_helper, 'check_password', side_effect=[True, False]) as check:
            self.login('alice', AUTH_HELPER='/run/motuz-auth.sock')
            with self.assertRaises(HTTP_401_UNAUTHORIZED):
                self.login('alice', AUTH_HELPER='/run/motuz-auth.sock')
        check.assert_called_with('/run/motuz-auth.sock', 'alice', 'pw')
        pam.assert_not_called()

    def test_root_and_the_service_account_are_refused(self):
        pam = mock.MagicMock()
        pam.return_value.code = 0
        me = pwd.getpwuid(os.geteuid()).pw_name
        with mock.patch.object(auth_manager, 'pam', pam):
            for user in ('root', me):
                with self.assertRaises(HTTP_401_UNAUTHORIZED):
                    self.login(user, AUTH_HELPER=None)
        pam.assert_not_called()
        self.assertIsNone(auth_manager._login_refused('no-such-user-motuz'))


class TestNodeCheck(unittest.TestCase):

    def test_required_paths(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(os.rmdir, tmp)
        env = {'MOTUZ_REQUIRED_PATHS': '/nonexistent/motuz, /:' + tmp + ',relative'}
        problems = node_check.required_paths_problems(env)
        self.assertEqual(len(problems), 3, problems)
        self.assertIn('/nonexistent/motuz is not a directory', problems[0])
        self.assertIn(tmp + ' is not a mount point', problems[1])
        self.assertIn('relative is not an absolute path', problems[2])
        self.assertEqual(node_check.required_paths_problems({}), [])

    def test_hung_mount(self):
        def hang(path, mount):
            time.sleep(5)
        with mock.patch.object(node_check, '_check_path', side_effect=hang):
            problems = node_check.required_paths_problems({'MOTUZ_REQUIRED_PATHS': '/fh/fast'}, timeout=0.2)
        self.assertEqual(problems, ['/fh/fast does not respond (hung mount?)'])

    def test_script_refuses_to_start(self):
        env = dict(os.environ, MOTUZ_REQUIRED_PATHS='/nonexistent/motuz')
        out = subprocess.run([sys.executable, '-I', os.path.join(BACKEND, 'api', 'utils', 'node_check.py'), 'start'],
                             env=env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 1)
        self.assertIn('/nonexistent/motuz is not a directory', out.stderr)
        self.assertIn('refusing to start the worker', out.stderr)
        env['MOTUZ_REQUIRED_PATHS'] = '/'
        out = subprocess.run([sys.executable, '-I', os.path.join(BACKEND, 'api', 'utils', 'node_check.py'), 'start'],
                             env=env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_versions(self):
        version = node_check.local_version(REPO)
        self.assertEqual(len(version['code']), 16)
        self.assertEqual(node_check.code_version(REPO), version['code'])
        self.assertEqual(node_check.version_problems(version, dict(version)), [])
        other = dict(version, code='0' * 16, rclone='v0.0.1')
        self.assertEqual(len(node_check.version_problems(version, other)), 2)
        self.assertEqual(node_check.version_problems(version, None), ['the expected version is unknown'])

    def test_jobs_fail_on_a_node_without_its_mounts(self):
        from api.tasks import celery_tasks
        with mock.patch.dict(os.environ, {'MOTUZ_REQUIRED_PATHS': '/nonexistent/motuz'}):
            with self.assertRaises(RuntimeError) as cm:
                celery_tasks._ensure_node_ready()
        self.assertIn('cannot run jobs: /nonexistent/motuz is not a directory', str(cm.exception))
        with mock.patch.dict(os.environ, {}):
            os.environ.pop('MOTUZ_REQUIRED_PATHS', None)
            celery_tasks._ensure_node_ready()


class TestTraefikArgs(unittest.TestCase):

    def setUp(self):
        spec = importlib.util.spec_from_file_location('traefik_args', os.path.join(REPO, 'bin', 'systemd', 'traefik_args.py'))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def test_the_compose_flags_with_this_install(self):
        with open(os.path.join(REPO, 'docker-compose.yml')) as f:
            flags = self.module.compose_flags(f.read())
        self.assertIn('--entryPoints.websecure.http.encodedCharacters.allowEncodedSlash=false', flags)
        out = self.module.systemd_flags(flags, '/var/lib/motuz/motuz/deployment/docker/traefik/dynamic',
                                        '/var/lib/motuz/data/traefik/acme.json', {'MOTUZ_ACME_EMAIL': 'a@example.org'})
        self.assertEqual(len(out), len(flags))
        self.assertIn('--providers.file.directory=/var/lib/motuz/motuz/deployment/docker/traefik/dynamic', out)
        self.assertIn('--certificatesResolvers.letsencrypt.acme.storage=/var/lib/motuz/data/traefik/acme.json', out)
        self.assertIn('--certificatesResolvers.letsencrypt.acme.email=a@example.org', out)
        self.assertIn('--certificatesResolvers.letsencrypt.acme.caServer=https://acme-v02.api.letsencrypt.org/directory', out)
        self.assertFalse(any('#' in f or '${' in f or '/etc/traefik' in f for f in out))

    def test_refuses_what_it_cannot_pass_safely(self):
        with self.assertRaises(ValueError):
            self.module.systemd_flags(['--entryPoints.web.address=:80'], '/d', '/a', {})
        with self.assertRaises(ValueError):
            self.module.systemd_flags(['--x=${MOTUZ_ACME_EMAIL}'], '/d', '/a', {'MOTUZ_ACME_EMAIL': 'a b'})


class TestDistroModules(unittest.TestCase):
    """Every bin/systemd/distro/<ID>.sh defines what install.sh, deploy.sh and uninstall.sh use"""

    MODULES = {'ubuntu': ('ubuntu', '26.04'), 'amzn': ('amzn', '2027')}
    VARIABLES = ('DISTRO_NAME', 'PG_BINDIR', 'REDIS_SERVER', 'REDIS_CLI', 'PAM_TEMPLATE', 'DISTRO_SERVICES',
                 'DISTRO_PG_SERVICE', 'DISTRO_REDIS_SERVICE', 'DEFAULT_POSTGRES', 'DEFAULT_REDIS')
    FUNCTIONS = ('distro_supported', 'distro_install_packages', 'distro_install_worker_packages', 'distro_firewall_hint',
                 'distro_system_postgres_prepare', 'distro_system_postgres_set_port')

    def module(self, name, os_id, version):
        script = ('REPO_DIR="$1"; source "$1/bin/systemd/distro/$2.sh"; ID="$3"; VERSION_ID="$4"; '
                  'for v in ' + ' '.join(self.VARIABLES) + ' DISTRO_PYTHON; do printf "%s=%s\\n" "$v" "${!v:-}"; done; '
                  'for f in ' + ' '.join(self.FUNCTIONS) + '; do [ "$(type -t "$f")" = function ] && echo "fn=$f"; done; '
                  'distro_supported && echo supported=1 || echo supported=0')
        out = subprocess.run(['bash', '-c', script, 'bash', REPO, name, os_id, version], capture_output=True, text=True, check=True)
        values = dict(line.split('=', 1) for line in out.stdout.splitlines())
        values['functions'] = [line[3:] for line in out.stdout.splitlines() if line.startswith('fn=')]
        return values

    def test_the_contract(self):
        self.assertEqual(sorted(f[:-3] for f in os.listdir(os.path.join(REPO, 'bin', 'systemd', 'distro'))), sorted(self.MODULES))
        for name, (os_id, version) in self.MODULES.items():
            with self.subTest(name):
                values = self.module(name, os_id, version)
                for variable in self.VARIABLES:
                    self.assertTrue(values[variable], variable)
                self.assertEqual(sorted(values['functions']), sorted(self.FUNCTIONS))
                self.assertEqual(values['supported'], '1')
                self.assertTrue(os.path.isfile(values['PAM_TEMPLATE']), values['PAM_TEMPLATE'])
                self.assertTrue(values['PG_BINDIR'].startswith('/') and values['REDIS_SERVER'].startswith('/'))
                # the unit's placeholders are replaced with these paths (install_units)
                self.assertNotIn('|', values['PG_BINDIR'] + values['REDIS_SERVER'])

    def test_only_its_release(self):
        self.assertEqual(self.module('amzn', 'amzn', '2023')['supported'], '0')
        self.assertEqual(self.module('ubuntu', 'ubuntu', '24.04')['supported'], '0')
        self.assertEqual(self.module('amzn', 'ubuntu', '2027')['supported'], '0')

    def test_amazon_linux(self):
        values = self.module('amzn', 'amzn', '2027')
        # no RabbitMQ or Redis packages on AL2027: Valkey is the broker; its own Python 3.14
        self.assertEqual(values['REDIS_SERVER'], '/usr/bin/valkey-server')
        self.assertEqual(values['DISTRO_PYTHON'], '/usr/bin/python3.14')
        self.assertIn('valkey.service', values['DISTRO_SERVICES'].split())
        with open(values['PAM_TEMPLATE']) as f:
            pam = [line.split() for line in f if line.strip() and not line.startswith('#')]
        self.assertEqual(pam, [['auth', 'include', 'password-auth'], ['account', 'include', 'password-auth']])
        # Ubuntu 26.04 uses its own Python 3.14 as well
        self.assertEqual(self.module('ubuntu', 'ubuntu', '26.04')['DISTRO_PYTHON'], '/usr/bin/python3.14')

    def test_defaults_per_distribution(self):
        # Ubuntu uses the distribution's PostgreSQL and Redis services, Amazon Linux its private instances
        ubuntu, amzn = self.module('ubuntu', 'ubuntu', '26.04'), self.module('amzn', 'amzn', '2027')
        self.assertEqual((ubuntu['DEFAULT_POSTGRES'], ubuntu['DEFAULT_REDIS']), ('system', 'system'))
        self.assertEqual((amzn['DEFAULT_POSTGRES'], amzn['DEFAULT_REDIS']), ('private', 'private'))
        self.assertEqual(ubuntu['DISTRO_PG_SERVICE'], 'postgresql.service')
        self.assertEqual(ubuntu['DISTRO_REDIS_SERVICE'], 'redis-server.service')


def read_script(name):
    with open(os.path.join(REPO, 'bin', 'systemd', name)) as f:
        return f.read()


def bash_lib(script, **env):
    """Runs `script` with bin/systemd/_lib.sh and _system_services.sh sourced"""
    code = 'set -euo pipefail; REPO_DIR=%s; source %s/bin/systemd/_lib.sh; source %s/bin/systemd/_system_services.sh; %s' % (
        REPO, REPO, REPO, script)
    return subprocess.run(['bash', '-c', code], capture_output=True, text=True, env=dict(os.environ, **env))


class TestDefaultHome(unittest.TestCase):
    """install.sh's home of a new account (_lib.sh home_choice / default_home)"""

    def choice(self, *facts):
        return bash_lib('home_choice ' + ' '.join(map(str, facts))).stdout.strip()

    def test_more_space_on_a_local_home(self):
        self.assertEqual(self.choice('ext4', 0, 32 << 30, 2 << 30), 'home')
        self.assertEqual(self.choice('xfs', 0, 32 << 30, 2 << 30), 'home')

    def test_var_lib_otherwise(self):
        for fstype in ('nfs4', 'nfs', 'cifs', 'smb3', 'fuse.sshfs', 'autofs', 'ceph', 'lustre', 'gpfs', 'beegfs', '9p'):
            self.assertEqual(self.choice(fstype, 0, 32 << 30, 2 << 30), 'var', fstype)
        self.assertEqual(self.choice('ext4', 1, 32 << 30, 2 << 30), 'var', 'the same filesystem')
        self.assertEqual(self.choice('ext4', 0, 2 << 30, 32 << 30), 'var', 'less space')
        self.assertEqual(self.choice('ext4', 0, 5, 5), 'var', 'as much space')

    def test_default_home_is_one_of_the_two(self):
        self.assertIn(bash_lib('default_home motuz').stdout.strip(), ('/home/motuz', '/var/lib/motuz'))

    def test_install_uses_it_and_refuses_a_network_home(self):
        install = open(os.path.join(REPO, 'bin/systemd/install.sh')).read()
        self.assertIn('HOME_DIR=$(default_home "$ACCOUNT")', install)
        self.assertIn('is on a network filesystem', install)


class TestNetworkTuning(unittest.TestCase):
    """install.sh's /etc/sysctl.d/61-motuz-network.conf (_lib.sh network_tuning_conf)"""

    def conf(self, **files):
        tmp = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ['rm', '-rf', tmp])
        for name, value in files.items():
            path = os.path.join(tmp, *name.split('__'))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w') as f:
                f.write(value + '\n')
        out = bash_lib('network_tuning_conf %s' % tmp)
        self.assertEqual(out.returncode, 0, out.stderr)
        return dict(line.split(' = ', 1) for line in out.stdout.splitlines() if not line.startswith('#'))

    def test_raises_ubuntu_defaults_and_enables_bbr(self):
        values = self.conf(net__core__rmem_max='4194304', net__core__wmem_max='4194304',
                           net__ipv4__tcp_rmem='4096\t131072\t33554432', net__ipv4__tcp_wmem='4096\t16384\t4194304',
                           net__ipv4__tcp_available_congestion_control='reno cubic bbr')
        self.assertEqual(values, {
            'net.core.rmem_max': '134217728', 'net.core.wmem_max': '134217728',
            'net.ipv4.tcp_rmem': '4096 131072 134217728', 'net.ipv4.tcp_wmem': '4096 16384 134217728',
            'net.core.default_qdisc': 'fq', 'net.ipv4.tcp_congestion_control': 'bbr'})

    def test_never_lowers_and_no_bbr_without_the_module(self):
        values = self.conf(net__core__rmem_max='536870912', net__core__wmem_max='4194304',
                           net__ipv4__tcp_rmem='8192 262144 536870912', net__ipv4__tcp_wmem='4096 16384 4194304',
                           net__ipv4__tcp_available_congestion_control='reno cubic')
        self.assertEqual(values['net.core.rmem_max'], '536870912')
        self.assertEqual(values['net.ipv4.tcp_rmem'], '8192 262144 536870912')
        self.assertEqual(values['net.ipv4.tcp_wmem'], '4096 16384 134217728')
        self.assertNotIn('net.ipv4.tcp_congestion_control', values)
        self.assertNotIn('net.core.default_qdisc', values)

    def test_missing_files(self):
        values = self.conf()
        self.assertEqual(values['net.ipv4.tcp_wmem'], '4096 131072 134217728')

    def test_install_and_uninstall_use_it(self):
        with open(os.path.join(REPO, 'bin', 'systemd', 'install.sh')) as f:
            install = f.read()
        with open(os.path.join(REPO, 'bin', 'systemd', 'uninstall.sh')) as f:
            uninstall = f.read()
        self.assertIn('network_tuning_conf > "$TMP/61-motuz-network.conf"', install)
        self.assertIn('--no-network-tuning) NETWORK_TUNING=0', install)
        self.assertIn('rm -f /etc/sysctl.d/61-motuz-network.conf /etc/modules-load.d/motuz-bbr.conf', uninstall)


class TestServiceModes(unittest.TestCase):
    """Where PostgreSQL and the broker live: private (the account's), system (the distribution's), external"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ['rm', '-rf', self.tmp])
        self.settings = os.path.join(self.tmp, 'motuz.env')
        self.pgdata = os.path.join(self.tmp, 'pg')

    def write(self, text):
        with open(self.settings, 'w') as f:
            f.write(text)

    def mode(self, function, *args):
        out = bash_lib('%s %s' % (function, ' '.join(args)))
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def test_database_mode_explicit(self):
        for mode in ('private', 'system', 'external'):
            self.write('MOTUZ_DATABASE_MODE="%s"\nMOTUZ_DATABASE_HOST=127.0.0.1:5432\n' % mode)
            self.assertEqual(self.mode('database_mode', self.settings, self.pgdata), mode)

    def test_database_mode_inferred_for_installs_without_the_setting(self):
        self.write('MOTUZ_DATABASE_HOST=127.0.0.1:5432\n')
        self.assertEqual(self.mode('database_mode', self.settings, self.pgdata), 'unset')
        os.makedirs(self.pgdata)
        with open(os.path.join(self.pgdata, 'PG_VERSION'), 'w') as f:
            f.write('18\n')
        self.assertEqual(self.mode('database_mode', self.settings, self.pgdata), 'private')  # an existing install keeps its cluster
        self.write('MOTUZ_DATABASE_HOST=db.example.org:5432\n')
        self.assertEqual(self.mode('database_mode', self.settings, self.pgdata), 'external')

    def test_invalid_mode_is_refused(self):
        self.write('MOTUZ_DATABASE_MODE=docker\n')
        out = bash_lib('database_mode %s %s' % (self.settings, self.pgdata))
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('use private, system or external', out.stderr)

    def test_broker_mode(self):
        self.write('')
        self.assertEqual(self.mode('broker_mode', self.settings, self.tmp), 'unset')
        with open(os.path.join(self.tmp, 'redis.conf'), 'w') as f:
            f.write('port 0\n')
        self.assertEqual(self.mode('broker_mode', self.settings, self.tmp), 'private')
        self.write('MOTUZ_BROKER_MODE=system\n')
        self.assertEqual(self.mode('broker_mode', self.settings, self.tmp), 'system')

    def test_existing_installs_never_switch_silently(self):
        pick = lambda option, existing, default: bash_lib('pick_mode PostgreSQL MOTUZ_DATABASE_MODE "%s" %s %s' % (option, existing, default))
        # no option: the existing mode wins over the distribution's default
        self.assertEqual(pick('', 'private', 'system').stdout.strip(), 'private')
        self.assertEqual(pick('', 'system', 'private').stdout.strip(), 'system')
        self.assertEqual(pick('', 'external', 'system').stdout.strip(), 'external')
        # a fresh install: the option, else the default
        self.assertEqual(pick('', 'unset', 'system').stdout.strip(), 'system')
        self.assertEqual(pick('private', 'unset', 'system').stdout.strip(), 'private')
        # explicit private -> system is allowed; system -> private and anything for an external database are refused
        self.assertEqual(pick('system', 'private', 'private').stdout.strip(), 'system')
        refused = pick('private', 'system', 'system')
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('already runs as a system service', refused.stderr)
        self.assertNotEqual(pick('system', 'external', 'system').returncode, 0)

    def test_units_depend_on_a_database_service_only_when_it_is_private(self):
        def install(db, broker):
            dest = tempfile.mkdtemp(dir=self.tmp)
            out = bash_lib('PG_BINDIR=/usr/lib/postgresql/18/bin; REDIS_SERVER=/usr/bin/redis-server; install_units %s %s %s' % (dest, db, broker))
            self.assertEqual(out.returncode, 0, out.stderr)
            files = {}
            for root, _, names in os.walk(dest):
                for name in names:
                    with open(os.path.join(root, name)) as f:
                        files[os.path.relpath(os.path.join(root, name), dest)] = f.read()
            return files

        files = install('private', 'private')
        self.assertIn('motuz-postgres.service', files)
        self.assertIn('motuz-redis.service', files)
        self.assertIn('Requires=motuz-postgres.service', files['motuz-app.service.d/10-postgres.conf'])
        self.assertIn('Requires=motuz-postgres.service', files['motuz-celery.service.d/10-postgres.conf'])
        self.assertIn('Wants=motuz-postgres.service', files['motuz.target.d/10-postgres.conf'])
        self.assertIn('Wants=motuz-redis.service', files['motuz.target.d/10-redis.conf'])
        self.assertIn('/usr/lib/postgresql/18/bin/postgres', files['motuz-postgres.service'])

        files = install('system', 'system')  # also the external database: nothing local is wanted, required or started
        self.assertEqual(sorted(files), ['motuz-app.service', 'motuz-celery.service', 'motuz-cert-reload.path',
                                         'motuz-cert-reload.service', 'motuz-cert-reload.timer', 'motuz-traefik.service', 'motuz.target'])
        for name, text in files.items():
            text = ''.join(line for line in text.splitlines(True) if not line.startswith('#'))
            self.assertNotIn('motuz-postgres', text, name)
            self.assertNotIn('motuz-redis', text, name)

        files = install('system', 'private')
        self.assertNotIn('motuz-postgres.service', files)
        self.assertIn('motuz-redis.service', files)
        self.assertNotIn('motuz-postgres.service.d', ' '.join(files))
        self.assertNotIn('10-postgres.conf', ' '.join(files))

    def test_units_in_the_repository_do_not_name_the_database_or_broker_services(self):
        for name in ('motuz-app.service', 'motuz-celery.service', 'motuz.target'):
            with open(os.path.join(REPO, 'deployment', 'systemd', 'user', name)) as f:
                text = ''.join(line for line in f if not line.startswith('#'))
            self.assertNotIn('motuz-postgres', text, name)
            self.assertNotIn('motuz-redis', text, name)

    def test_system_redis_acl_line(self):
        # the generated config never contains the password, only its SHA-256, and denies the dangerous commands
        with open(os.path.join(REPO, 'bin', 'systemd', '_system_services.sh')) as f:
            text = f.read()
        self.assertIn('user default off', text)
        self.assertIn('port 0', text)
        self.assertIn('unixsocketperm 770', text)
        self.assertIn('-@admin -@dangerous -@scripting', text)


@unittest.skipIf(os.geteuid() == 0, 'config.sh refuses to run as root')
class TestAssistantSupport(unittest.TestCase):
    """bin/systemd/config.sh and the files for a Claude Code deployment (README, "Deploy with an AI assistant")"""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ['rm', '-rf', self.home])
        config = os.path.join(self.home, '.config', 'motuz')
        os.makedirs(config)
        with open(os.path.join(config, 'motuz.env'), 'w') as f:
            f.write('MOTUZ_DATABASE_MODE="system"\nMOTUZ_OPERATOR_NAME="Lab"\n')
        with open(os.path.join(config, 'secrets.env'), 'w') as f:
            f.write('MOTUZ_FLASK_SECRET_KEY="topsecretvalue"\nMOTUZ_GDRIVE_CLIENT_SECRET=""\n')
        self.config = config

    def run_config(self, *args):
        return subprocess.run([os.path.join(REPO, 'bin', 'systemd', 'config.sh'), *args], capture_output=True, text=True,
                              env=dict(os.environ, HOME=self.home))

    def test_show_never_prints_secrets(self):
        out = self.run_config('show')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('MOTUZ_OPERATOR_NAME="Lab"', out.stdout)
        self.assertIn('MOTUZ_FLASK_SECRET_KEY: set', out.stdout)
        self.assertIn('MOTUZ_GDRIVE_CLIENT_SECRET: empty', out.stdout)
        self.assertNotIn('topsecretvalue', out.stdout + out.stderr)

    def test_set_writes_settings_only(self):
        out = self.run_config('set', 'MOTUZ_CONTACT_EMAIL', 'admin@example.org')
        self.assertEqual(out.returncode, 0, out.stderr)
        with open(os.path.join(self.config, 'motuz.env')) as f:
            self.assertIn('MOTUZ_CONTACT_EMAIL="admin@example.org"', f.read())
        for key in ('MOTUZ_FLASK_SECRET_KEY', 'MOTUZ_SMTP_PASSWORD', 'MOTUZ_X_TOKEN'):  # secrets
            self.assertNotEqual(self.run_config('set', key, 'x').returncode, 0, key)
        for key in ('MOTUZ_DATABASE_MODE', 'MOTUZ_DATABASE_HOST', 'MOTUZ_AUTH_HELPER'):  # managed by install.sh/deploy.sh
            self.assertNotEqual(self.run_config('set', key, 'x').returncode, 0, key)
        self.assertNotEqual(self.run_config('set', 'PATH', '/x').returncode, 0)
        with open(os.path.join(self.config, 'secrets.env')) as f:
            self.assertNotIn('"x"', f.read())

    def test_ask_secret_needs_a_terminal_and_a_known_name(self):
        self.assertNotEqual(self.run_config('ask-secret', 'MOTUZ_FLASK_SECRET_KEY').returncode, 0)
        out = self.run_config('ask-secret', 'MOTUZ_GDRIVE_CLIENT_SECRET')  # no tty in the test
        self.assertNotEqual(out.returncode, 0)
        with open(os.path.join(self.config, 'secrets.env')) as f:
            self.assertIn('MOTUZ_GDRIVE_CLIENT_SECRET=""', f.read())

    def test_guardrail_settings(self):
        with open(os.path.join(REPO, 'deployment', 'systemd', 'claude', 'settings.json')) as f:
            settings = json.load(f)
        permissions = settings['permissions']
        self.assertEqual(permissions['defaultMode'], 'default')
        self.assertEqual(permissions['disableBypassPermissionsMode'], 'disable')
        for rule in ('Bash(sudo:*)', 'Bash(su:*)', 'Read(~/.config/motuz/secrets.env)', 'Edit(~/.config/motuz/secrets.env)'):
            self.assertIn(rule, permissions['deny'])
        # nothing the playbook needs is denied, and nothing allowed can escalate or read secrets
        for rule in permissions['allow']:
            self.assertNotIn('sudo', rule)
            self.assertNotIn('secrets.env', rule)
        self.assertFalse(set(permissions['allow']) & set(permissions['deny']))

    def test_playbook(self):
        path = os.path.join(REPO, '.claude', 'skills', 'motuz-deploy', 'SKILL.md')
        with open(path) as f:
            text = f.read()
        front = text.split('---')[1]
        self.assertIn('name: motuz-deploy', front)
        self.assertIn('description:', front)
        self.assertIn('disable-model-invocation: true', front)
        # every script it tells the agent to run exists
        for script in ('bin/systemd/deploy.sh', 'bin/systemd/config.sh', 'bin/systemd/smoke_test.py'):
            self.assertIn(script, text)
            self.assertTrue(os.access(os.path.join(REPO, script), os.X_OK), script)


class TestRootSafety(unittest.TestCase):
    """What root (install.sh) takes from the account's files and writes into its tree"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ['rm', '-rf', self.tmp])

    def lib(self, script):
        # `runuser -u ACCOUNT -- cmd` stands in as `cmd` (the tests do not run as root)
        return bash_lib('ACCOUNT=tester; runuser() { shift 3; "$@"; }; ' + script)

    def test_all_scripts_parse(self):
        scripts = [os.path.join(REPO, 'bin', 'systemd', f) for f in os.listdir(os.path.join(REPO, 'bin', 'systemd')) if f.endswith('.sh')]
        scripts += [os.path.join(REPO, 'bin', 'systemd', 'distro', f) for f in os.listdir(os.path.join(REPO, 'bin', 'systemd', 'distro'))]
        self.assertGreater(len(scripts), 8)
        for script in scripts:
            out = subprocess.run(['bash', '-n', script], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, script + out.stderr)

    def test_validation_of_secrets_and_ports(self):
        good = 'a' * 64
        for script, ok in (("valid_secret %s" % good, True), ("valid_secret ''", False), ("valid_secret %s" % ('a' * 63), False),
                           ("valid_secret '%s'" % (good[:-1] + "'; \\! id #"), False), ("valid_secret 'A%s'" % ('a' * 63), False),
                           ("valid_port 5432", True), ("valid_port 0", False), ("valid_port 65536", False),
                           ("valid_port '5432 -c x'", False), ("valid_port ''", False), ("valid_port 5433;", True)):
            out = bash_lib(script.rstrip(';'))
            self.assertEqual(out.returncode == 0, ok, script)

    def test_account_env_roundtrip_with_special_characters(self):
        path = os.path.join(self.tmp, 'x.env')
        out = self.lib('account_env_set %s A \'q"z\\w $x\'; account_env_set %s B 2; account_env_set %s A new; '
                       'printf "%%s|%%s" "$(account_env_get %s A)" "$(account_env_get %s B)"' % ((path,) * 5))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout, 'new|2')
        out = self.lib('account_env_set %s C \'q"z\\w $x\'; account_env_get %s C' % (path, path))
        self.assertEqual(out.stdout, 'q"z\\w $x')
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_account_env_set_follows_the_symlink_as_the_account_only(self):
        target = os.path.join(self.tmp, 'target.env')
        link = os.path.join(self.tmp, 'link.env')
        with open(target, 'w') as f:
            f.write('K="1"\n')
        os.symlink(target, link)
        out = self.lib('account_env_set %s K 2' % link)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(os.path.islink(link))  # the link itself is kept, the target updated
        with open(target) as f:
            self.assertEqual(f.read(), 'K="2"\n')

    def test_env_helpers_never_put_the_value_on_a_command_line(self):
        # every local user sees command lines (ps): python3 and awk log their arguments here
        bindir = os.path.join(self.tmp, 'bin')
        os.mkdir(bindir)
        argv_log = os.path.join(self.tmp, 'argv.log')
        for tool in ('python3', 'awk'):
            shim = os.path.join(bindir, tool)
            with open(shim, 'w') as f:
                f.write('#!/bin/sh\nprintf "%%s\\n" "$*" >> %s\nexec /usr/bin/%s "$@"\n' % (argv_log, tool))
            os.chmod(shim, 0o755)
        path = os.path.join(self.tmp, 'secrets.env')
        with open(path, 'w') as f:
            f.write('A="old"\nB="1"\nA="dup"\n')
        os.chmod(path, 0o640)
        secret = 'GOCSPX-not-on-the-command-line'
        out = self.lib('PATH=%s:$PATH; env_set %s A %s; account_env_set %s C %s; env_line D %s; printf "|%%s" "$(env_get %s A)"'
                       % (bindir, path, secret, path, secret, secret, path))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(out.stdout.startswith('D="%s"\n' % secret), out.stdout)
        self.assertTrue(out.stdout.endswith('|' + secret), out.stdout)
        with open(argv_log) as f:
            logged = f.read()
        self.assertIn('secrets.env', logged)  # the shims ran
        self.assertNotIn(secret, logged)
        with open(path) as f:
            self.assertEqual(f.read(), 'A="%s"\nB="1"\nC="%s"\n' % (secret, secret))  # duplicate A dropped
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o640)
        out = self.lib('env_set %s E "$(printf "a\\nb")"' % path)
        self.assertNotEqual(out.returncode, 0)

    def make_pair(self, name):
        cert, key = os.path.join(self.tmp, name + '.pem'), os.path.join(self.tmp, name + '.key')
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=' + name,
                        '-keyout', key, '-out', cert], check=True, capture_output=True)
        return cert, key

    def test_tls_files_are_linked_into_the_certificates_directory(self):
        certs = os.path.join(self.tmp, 'certs')
        os.mkdir(certs)
        for name in ('cert.crt', 'cert.key'):
            with open(os.path.join(certs, name), 'w') as f:
                f.write('self-signed ' + name)
        cert, key = self.make_pair('a')
        other_cert, other_key = self.make_pair('b')
        out = self.lib('tls_files_link %s %s %s' % (certs, cert, key))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(os.readlink(os.path.join(certs, 'cert.crt')), cert)
        self.assertEqual(os.readlink(os.path.join(certs, 'cert.key')), key)
        with open(os.path.join(certs, 'cert.key.old')) as f:
            self.assertEqual(f.read(), 'self-signed cert.key')  # the old regular files are kept
        out = self.lib('tls_files_link %s %s %s' % (certs, other_cert, other_key))  # a link is replaced, not kept as .old
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(os.readlink(os.path.join(certs, 'cert.crt')), other_cert)
        with open(os.path.join(certs, 'cert.crt.old')) as f:
            self.assertEqual(f.read(), 'self-signed cert.crt')
        for args, message in (((cert, other_key), 'is not the key of'), (('relative.pem', key), 'absolute'),
                              ((os.path.join(self.tmp, 'missing.pem'), key), 'cannot read')):
            out = self.lib('tls_files_link %s %s %s' % ((certs,) + args))
            self.assertNotEqual(out.returncode, 0)
            self.assertIn(message, out.stderr)
        self.assertEqual(os.readlink(os.path.join(certs, 'cert.crt')), other_cert)  # a refused pair changes nothing

    def test_cert_reload_watches_the_directories_of_external_files(self):
        units = os.path.join(self.tmp, 'units')
        dropin = os.path.join(units, 'motuz-cert-reload.path.d', '10-tls-files.conf')
        out = self.lib('cert_reload_dropin %s /etc/letsencrypt/live/x/fullchain.pem /etc/letsencrypt/live/x/privkey.pem' % units)
        self.assertEqual(out.returncode, 0, out.stderr)
        with open(dropin) as f:
            self.assertEqual([l for l in f.read().splitlines() if not l.startswith('#')],
                             ['[Path]', 'PathChanged=/etc/letsencrypt/live/x'])
        out = self.lib('cert_reload_dropin %s /etc/ssl/a.crt /etc/ssl/private/a.key' % units)
        with open(dropin) as f:
            self.assertIn('PathChanged=/etc/ssl\nPathChanged=/etc/ssl/private\n', f.read())
        out = self.lib('cert_reload_dropin %s "" ""' % units)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertFalse(os.path.exists(os.path.dirname(dropin)))

    def test_cert_reload_units(self):
        def unit(name):
            with open(os.path.join(REPO, 'deployment', 'systemd', 'user', name)) as f:
                return f.read()
        self.assertIn('Wants=motuz-cert-reload.path motuz-cert-reload.timer', unit('motuz.target'))
        self.assertIn('PathChanged=%h/data/certs\n', unit('motuz-cert-reload.path'))
        self.assertIn('ExecStart=%h/motuz/bin/systemd/cert_reload.sh\n', unit('motuz-cert-reload.service'))
        for name in ('motuz-cert-reload.path', 'motuz-cert-reload.timer'):
            self.assertIn('PartOf=motuz.target', unit(name))
        # the reload touches the file provider's directory that deploy.sh gives Traefik
        self.assertIn('"$REPO_DIR/deployment/docker/traefik/dynamic"', read_script('deploy.sh'))
        self.assertIn('$REPO_DIR/deployment/docker/traefik/dynamic/motuz.yml', read_script('cert_reload.sh'))

    def test_the_sources_use_no_root_writes_inside_the_home(self):
        # the patterns that followed symlinks as root: install -d -o ACCOUNT, chown and cat/env_set
        # on files below $HOME_DIR in install.sh and _system_services.sh
        for name in ('install.sh', '_system_services.sh'):
            with open(os.path.join(REPO, 'bin', 'systemd', name)) as f:
                text = f.read()
            for line in text.splitlines():
                if line.lstrip().startswith('#'):
                    continue
                self.assertFalse('install -d' in line and '-o "$ACCOUNT"' in line and '$HOME_DIR' in line, line)
                self.assertFalse('chown "$ACCOUNT' in line, line)
                self.assertIsNone(re.search(r'(?<!account_)env_set "\$(WORKER_ENV|HANDOFF)"', line), line)

    def run_redis_in_use(self, conf_text, **env):
        conf = os.path.join(self.tmp, 'redis.conf')
        with open(conf, 'w') as f:
            f.write(conf_text)
        out = bash_lib('SYSTEM_REDIS_CONF=%s; DISTRO_REDIS_SERVICE=redis-server.service; systemctl() { return 1; }; redis_in_use' % conf)
        return out.returncode == 0, out.stdout.strip()

    def test_a_redis_in_use_is_not_taken_over(self):
        self.assertEqual(self.run_redis_in_use('bind 127.0.0.1 -::1\nport 6379\n# requirepass x\n'), (False, ''))
        self.assertEqual(self.run_redis_in_use('requirepass secret\n')[0], True)
        self.assertEqual(self.run_redis_in_use('bind 0.0.0.0\n')[0], True)
        self.assertEqual(self.run_redis_in_use('bind 127.0.0.1 10.1.2.3\n')[0], True)
        self.assertEqual(self.run_redis_in_use('port 6380\n')[0], True)
        self.assertEqual(self.run_redis_in_use('aclfile /etc/redis/users.acl\n')[0], True)
        self.assertEqual(self.run_redis_in_use('replicaof 10.0.0.1 6379\n')[0], True)

    def test_the_sudoers_rule_excludes_the_service_superusers(self):
        with open(os.path.join(REPO, 'bin', 'systemd', 'install.sh')) as f:
            text = f.read()
        self.assertEqual(text.count('!root, !postgres, !redis, !valkey'), 2)  # ALL form and --sudo-group form
        with open(os.path.join(REPO, 'README.md')) as f:
            readme = f.read()
        self.assertNotIn('(ALL, !root)', readme)


class TestSmokeTest(unittest.TestCase):

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ['rm', '-rf', self.home])
        spec = importlib.util.spec_from_file_location('smoke_test', os.path.join(REPO, 'bin', 'systemd', 'smoke_test.py'))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.password_file = os.path.join(self.home, '.motuz-test-pw')
        patcher = mock.patch.object(self.module, 'PASSWORD_FILE', self.password_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_only_this_host(self):
        for url in ('https://example.org', 'https://127.0.0.1.evil.org', 'http://127.0.0.1', 'https://localhost@evil.org', 'https://127.0.0.1:80/x'):
            with self.assertRaises(SystemExit, msg=url):
                self.module.main(['smoke', 'alice', '/a', '/b', url])

    def test_password_file_must_be_ours_and_private(self):
        with open(self.password_file, 'w') as f:
            f.write('pw\n')
        os.chmod(self.password_file, 0o644)
        with self.assertRaises(SystemExit):
            self.module.main(['smoke', 'alice', '/a', '/b'])
        os.chmod(self.password_file, 0o600)
        self.assertEqual(self.module.read_password(), 'pw')
        os.remove(self.password_file)
        os.symlink('/etc/passwd', self.password_file)
        with self.assertRaises(SystemExit):
            self.module.read_password()

    def test_the_copy_job_has_copy_links(self):
        with open(self.password_file, 'w') as f:
            f.write('pw')
        os.chmod(self.password_file, 0o600)
        calls = []

        class Response:
            status = 200

            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(self.body).encode()

        def urlopen(request, context=None, timeout=None):
            calls.append((request.get_method(), request.full_url, request.data))
            if request.full_url.endswith('/system/info/'):
                return Response({'message': 'healthy'})
            if request.full_url.endswith('/auth/login/'):
                return Response({'access': 't'})
            if request.get_method() == 'POST' and request.full_url.endswith('/copy-jobs/'):
                return Response({'id': 7})
            if request.full_url.endswith('/copy-jobs/7'):
                return Response({'progress_state': 'SUCCESS'})
            return Response(None)

        with mock.patch.object(self.module.urllib.request, 'urlopen', urlopen):
            self.assertEqual(self.module.main(['smoke', 'alice', '/a', '/b']), 0)
        created = [json.loads(c[2]) for c in calls if c[1].endswith('/copy-jobs/') and c[0] == 'POST'][0]
        self.assertEqual(created['copy_links'], True)
        self.assertTrue(all(c[1].startswith('https://127.0.0.1/') for c in calls))

    def test_guardrail_settings_after_review(self):
        with open(os.path.join(REPO, 'deployment', 'systemd', 'claude', 'settings.json')) as f:
            permissions = json.load(f)['permissions']
        for rule in permissions['allow']:
            self.assertNotIn('git diff', rule)  # --no-index reads any file, --output writes
            self.assertNotIn('git log', rule)
        for rule in ('Bash(*--no-index*)', 'Bash(*--output*)', 'Bash(*secret*)', 'Bash(*cert.key*)', 'Bash(*acme.json*)',
                     'Bash(*credentials.json*)', 'Read(~/data/traefik/**)', 'Read(~/.motuz-test-pw)'):
            self.assertIn(rule, permissions['deny'])


if __name__ == '__main__':
    unittest.main()
