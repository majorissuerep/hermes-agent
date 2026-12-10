"""A multiplexing gateway serving default + secondary profiles, for tests that drive its authority."""
from contextlib import contextmanager
import json
from pathlib import Path
import signal
import subprocess
import sys
import time

from tests.gateway.test_normal_runtime_boot import control
from tests.fixtures.child_env import hermes_child_env


@contextmanager
def multiplex_daemon(tmp_path, profiles=('warm', 'cold'), env=None):
    """One ``gateway.run`` serving default + *profiles*; yields (root, descriptor, env). *env* adds to the
    gateway's environment (``HERMES_DASHBOARD_SESSION_TOKEN``: a host-scoped bearer for ``/api/ws``)."""
    extra_env = dict(env or {})
    home, user = tmp_path / 'state', tmp_path / 'user'
    home.mkdir(mode=0o700)
    user.mkdir()
    for name in profiles:
        secondary = home / 'profiles' / name
        secondary.mkdir(parents=True)
        (secondary / 'config.yaml').write_text(json.dumps({
            'model': {'provider': 'custom', 'default': name + '-model', 'base_url': 'http://127.0.0.1:1/v1'}}))
    (home / 'config.yaml').write_text(json.dumps({
        'gateway': {'multiplex_profiles': True},
        'model': {'provider': 'custom', 'default': 'launch-model', 'base_url': 'http://127.0.0.1:1/v1'},
        'auxiliary': {'title_generation': {'enabled': False}},
    }))
    root = Path(__file__).resolve().parents[2]  # the checkout
    env = hermes_child_env(('PATH', 'LANG', 'TZ', 'TIRITH_ENABLED'))
    env.update(HOME=str(user), USERPROFILE=str(user), HERMES_HOME=str(home), PYTHONPATH=str(root),
               PYTHONUNBUFFERED='1', **extra_env)
    with (tmp_path / 'gateway.log').open('w+') as log:
        process = subprocess.Popen([sys.executable, '-m', 'gateway.run'], cwd=root, env=env,
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 60
            descriptor = {}
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    descriptor = control(home, 'identify')
                    if descriptor.get('state') == 'ready':
                        break
                except (OSError, ValueError):
                    pass
                time.sleep(.1)
            log.seek(0)
            assert descriptor.get('state') == 'ready', (descriptor, log.read())
            yield home, descriptor, env
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)

