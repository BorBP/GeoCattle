"""Demo pública: ingreso por rol, preparación de sus bases y movimiento de collares.

Los casos con base crean y borran solo geocattle_demo y geocattle_demo_template en el
servidor de TEST_DATABASE_URL. La API se prueba en otro proceso porque el modo demo se
define al importar la aplicación.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from pydantic import ValidationError

from geocattle import demo_prepare
from geocattle.demo import next_position
from geocattle.settings import Settings

BACKEND = Path(__file__).resolve().parents[1]
needs_database = pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'),
                                    reason='Requiere un servidor PostgreSQL/PostGIS de prueba')


def test_demo_mode_requires_simulation():
    assert Settings(app_env='simulation', demo_mode=True).demo_mode
    for environment in ('development', 'production'):
        with pytest.raises(ValidationError, match='DEMO_MODE'):
            Settings(app_env=environment, demo_mode=True, cookie_secure=True,
                     session_secret='x' * 40, ingest_key='y' * 40)


def test_passwordless_route_is_not_mounted_by_default():
    from geocattle.main import app
    assert not any(getattr(route, 'path', '') == '/api/v1/auth/demo' for route in app.routes)


def test_prepare_refuses_to_run_or_drop_outside_the_demo(monkeypatch):
    monkeypatch.delenv('DEMO_MODE', raising=False)
    with pytest.raises(RuntimeError, match='DEMO_MODE'):
        demo_prepare.prepare('postgresql://unused')
    with pytest.raises(ValueError, match='sus propias bases'):
        demo_prepare.drop(None, 'postgres')


def test_collars_without_fix_never_receive_coordinates():
    assert next_position({'gnss_valid': False, 'longitude': None, 'latitude': None}) == (None, None)


API_CHECK = """
import json
from fastapi.testclient import TestClient
from sqlalchemy import text
from geocattle.db import SessionLocal
from geocattle.demo import pulse
from geocattle.domain import check_timeouts
from geocattle.main import app
out = {'roles': {}}
for role in ('owner', 'worker', 'veterinarian', 'admin'):
    client = TestClient(app, base_url='https://testserver')
    login = client.post('/api/v1/auth/demo', json={'role': role}, headers={'origin': 'https://demo.example'})
    out['roles'][role] = [login.status_code, login.json().get('user', {}).get('role'),
                          client.get('/api/v1/dashboard').status_code, client.get('/api/v1/audit').status_code]
out['foreign_origin'] = TestClient(app).post('/api/v1/auth/demo', json={'role': 'owner'},
                                             headers={'origin': 'https://evil.example'}).status_code
with SessionLocal.begin() as db:
    before = db.scalar(text('SELECT count(*) FROM telemetry'))
    out['pulsed'] = pulse(db, 'test')
    db.flush()
    out['added'] = db.scalar(text('SELECT count(*) FROM telemetry')) - before
    check_timeouts(db)
    out['offline'] = db.scalar(text("SELECT count(*) FROM events WHERE type='communication_timeout' AND condition='active'"))
    out['animals'] = db.scalar(text('SELECT count(*) FROM animals'))
print(json.dumps(out))
"""


@needs_database
def test_demo_is_built_restored_when_idle_and_served_with_the_restricted_role(monkeypatch):
    admin_url = os.environ['TEST_DATABASE_URL'].replace('postgresql+psycopg://', 'postgresql://')
    secrets = {'APP_DATABASE_PASSWORD': 'ci-only-app-password-0123', 'DEMO_PASSWORD': 'ci-only-demo-password',
               'SESSION_SECRET': 'ci-only-session-secret-0123456789abcdef', 'INGEST_KEY': 'ci-only-ingest-key-0123456789abcdef'}
    for key, value in {**secrets, 'DEMO_MODE': 'true', 'APP_ENV': 'simulation', 'SIMULATION_ENABLED': 'true',
                       'ALLOWED_ORIGINS': 'https://demo.example', 'COOKIE_SECURE': 'true',
                       'PYTHONPATH': str(BACKEND)}.items():
        monkeypatch.setenv(key, value)
    admin = psycopg.connect(admin_url, autocommit=True)
    try:
        demo_prepare.drop(admin, demo_prepare.LIVE)
        demo_prepare.drop(admin, demo_prepare.TEMPLATE)
        assert demo_prepare.prepare(admin_url) == 'built'
        assert demo_prepare.prepare(admin_url) == 'kept'

        url = demo_prepare.app_url(admin_url, demo_prepare.LIVE, 'geocattle_app', secrets['APP_DATABASE_PASSWORD'])
        check = subprocess.run([sys.executable, '-c', API_CHECK], env={**os.environ, 'DATABASE_URL': url},
                               capture_output=True, text=True, timeout=120)
        assert check.returncode == 0, check.stderr[-2000:]
        result = json.loads(check.stdout.strip().splitlines()[-1])
        assert result['roles']['owner'] == [200, 'owner', 200, 200]
        assert result['roles']['worker'] == [200, 'worker', 200, 403]
        assert result['roles']['veterinarian'] == [200, 'veterinarian', 200, 403]
        assert result['roles']['admin'][0] == 422
        assert result['foreign_origin'] == 403
        assert result['pulsed'] == result['added'] == 6
        assert result['animals'] == 70
        # Las fechas se corren al clonar: ningún collar parte desconectado.
        assert result['offline'] == 0

        with psycopg.connect(demo_prepare.with_database(admin_url, demo_prepare.LIVE), autocommit=True) as live:
            live.execute("UPDATE animals SET name='Cambiado por un visitante'")
            old = {'version': demo_prepare.demo_version(), 'restored_at': '2020-01-01T00:00:00+00:00'}
            demo_prepare.set_comment(admin, demo_prepare.LIVE, old)
            assert demo_prepare.prepare(admin_url) == 'kept', 'Alguien ingresó hace poco'
            live.execute("UPDATE login_sessions SET authenticated_at = now() - interval '21 minutes'")
        assert demo_prepare.prepare(admin_url) == 'restored'
        with psycopg.connect(demo_prepare.with_database(admin_url, demo_prepare.LIVE)) as live:
            assert live.execute("SELECT count(*) FROM animals WHERE name='Cambiado por un visitante'").fetchone()[0] == 0
            assert live.execute('SELECT now() - max(received_at) < interval \'1 minute\' FROM telemetry').fetchone()[0]
            assert live.execute("SELECT count(*) FROM pg_trigger WHERE tgenabled='D'").fetchone()[0] == 0
    finally:
        demo_prepare.drop(admin, demo_prepare.LIVE)
        demo_prepare.drop(admin, demo_prepare.TEMPLATE)
        admin.close()
