"""Prepara las bases de la demo pública a partir de una conexión administrativa.

Mantiene dos bases propias, con nombres fijos, y no toca ninguna otra:

- ``geocattle_demo_template``: datos sintéticos completos. Se arma una vez por versión.
- ``geocattle_demo``: copia que usan los visitantes. Se vuelve a clonar, con las fechas
  corridas hasta ahora, cuando nadie ingresó en los últimos minutos.

Clonar evita repetir la semilla en cada arranque en frío.
"""
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg import sql

TEMPLATE = 'geocattle_demo_template'
LIVE = 'geocattle_demo'
LOCK = 804193821
CLONE_ATTEMPTS = 20
# La página se pausa a los 15 minutos: tras 20 sin ingresos ya no queda nadie usándola.
IDLE_MINUTES = 20
UNSHIFTED_TABLES = ('schema_migrations',)


def demo_version():
    """Cambia cuando cambian las migraciones o los datos de la demo."""
    here = Path(__file__).resolve()
    migrations = next(path for path in (here.parents[2] / 'database' / 'migrations', Path('/database/migrations'))
                      if path.exists())
    digest = hashlib.sha256()
    for path in [*sorted(migrations.glob('*.sql')), here, here.with_name('seed.py'), here.with_name('seed_v3.py')]:
        digest.update(path.name.encode() + path.read_bytes())
    return digest.hexdigest()[:16]


def with_database(admin_url, name):
    return psycopg.conninfo.make_conninfo(admin_url, dbname=name)


def app_url(admin_url, name, user=None, password=None):
    """URL de SQLAlchemy para una base de la demo, con las credenciales indicadas."""
    from sqlalchemy.engine import URL
    info = psycopg.conninfo.conninfo_to_dict(admin_url)
    query = {'sslmode': info['sslmode']} if info.get('sslmode') else {}
    return URL.create('postgresql+psycopg', user or info.get('user'), password or info.get('password'),
                      info.get('host'), int(info.get('port') or 5432), name, query).render_as_string(False)


def comment(admin, name):
    row = admin.execute("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=%s", (name,)).fetchone()
    try:
        return json.loads(row[0]) if row and row[0] else {}
    except ValueError:
        return {}


def set_comment(admin, name, value):
    admin.execute(sql.SQL('COMMENT ON DATABASE {} IS {}').format(sql.Identifier(name), sql.Literal(json.dumps(value))))


def drop(admin, name):
    if name not in (TEMPLATE, LIVE):
        raise ValueError('La demo solo puede borrar sus propias bases')
    admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))


def run_module(database_url, *module):
    result = subprocess.run([sys.executable, '-m', *module],
                            env={**os.environ, 'DATABASE_URL': database_url}, capture_output=True, text=True, timeout=600)
    if result.returncode:
        # La salida puede incluir datos de la conexión: se informa solo el tipo de error.
        last = (result.stderr.strip().splitlines() or ['sin detalle'])[-1].split(':')[0]
        raise RuntimeError(f'Falló {module[0]} al preparar la demo ({last})')


def build_template(admin, admin_url, version):
    drop(admin, TEMPLATE)
    admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(TEMPLATE)))
    url = app_url(admin_url, TEMPLATE)
    run_module(url, 'geocattle.migrate')
    run_module(url, 'geocattle.seed')
    run_module(url, 'geocattle.demo_prepare', 'seed')
    with psycopg.connect(with_database(admin_url, TEMPLATE), autocommit=True) as db:
        db.execute('ANALYZE')
    built_at = admin.execute('SELECT clock_timestamp()').fetchone()[0]
    set_comment(admin, TEMPLATE, {'version': version, 'built_at': built_at.isoformat()})
    # PostgreSQL no clona una base con sesiones abiertas: nadie más debe conectarse a la plantilla.
    admin.execute(sql.SQL('ALTER DATABASE {} WITH ALLOW_CONNECTIONS false').format(sql.Identifier(TEMPLATE)))


def clone(admin):
    """Clona la plantilla; espera a que terminen las sesiones que el servidor aún esté cerrando."""
    for attempt in range(CLONE_ATTEMPTS):
        try:
            admin.execute(sql.SQL('CREATE DATABASE {} TEMPLATE {}').format(
                sql.Identifier(LIVE), sql.Identifier(TEMPLATE)))
            return
        except psycopg.errors.ObjectInUse:
            if attempt == CLONE_ATTEMPTS - 1:
                raise
            time.sleep(.5)


def seed_team():
    """Agrega las cuentas de trabajador y veterinario y completa las membresías."""
    import secrets
    from uuid import uuid4

    from sqlalchemy import select

    from .db import SessionLocal
    from .demo import ACCOUNTS
    from .models import User
    from .security import hash_password
    from .seed_v3 import reconcile_legacy
    with SessionLocal.begin() as db:
        owner = db.scalar(select(User).where(User.username == ACCOUNTS['owner']))
        owner.full_name = 'Dueño de demostración'
        for role, name in (('worker', 'Trabajador de demostración'), ('veterinarian', 'Veterinario de demostración')):
            # Nadie conoce esta clave: la demo entra solo por /auth/demo.
            db.add(User(id=uuid4(), farm_id=owner.farm_id, username=ACCOUNTS[role], full_name=name, role=role,
                        password_hash=hash_password(secrets.token_urlsafe(32)), active=True))
        db.flush()
        reconcile_legacy(db)


def recently_used(admin_url, state, now):
    restored = datetime.fromisoformat(state['restored_at'])
    if (now - restored).total_seconds() < IDLE_MINUTES * 60:
        return True
    with psycopg.connect(with_database(admin_url, LIVE), autocommit=True) as db:
        return db.execute('SELECT coalesce(max(authenticated_at) > now() - make_interval(mins => %s), false) FROM login_sessions',
                          (IDLE_MINUTES,)).fetchone()[0]


def shift_dates(db, built_at):
    """Corre todas las fechas como si la plantilla se hubiera terminado de armar en este momento."""
    delta = db.execute('SELECT now() - %s::timestamptz', (built_at,)).fetchone()[0]
    columns = db.execute("""
        SELECT c.table_name, array_agg(c.column_name::text ORDER BY c.column_name)
        FROM information_schema.columns c JOIN information_schema.tables t USING (table_schema, table_name)
        WHERE c.table_schema='public' AND t.table_type='BASE TABLE' AND c.is_generated='NEVER'
          AND c.data_type='timestamp with time zone' AND c.table_name <> ALL(%s)
        GROUP BY c.table_name""", (list(UNSHIFTED_TABLES),)).fetchall()
    for table, names in columns:
        name = sql.Identifier(table)
        # El historial es inmutable para la aplicación; aquí se corre completo, sin cambiar su contenido.
        db.execute(sql.SQL('ALTER TABLE {} DISABLE TRIGGER USER').format(name))
        db.execute(sql.SQL('UPDATE {} SET {}').format(name, sql.SQL(', ').join(
            sql.SQL('{0} = {0} + {1}').format(sql.Identifier(column), sql.Literal(delta)) for column in names)))
        db.execute(sql.SQL('ALTER TABLE {} ENABLE TRIGGER USER').format(name))


def restore(admin, admin_url, version, now):
    drop(admin, LIVE)
    clone(admin)
    with psycopg.connect(with_database(admin_url, LIVE)) as db:
        shift_dates(db, comment(admin, TEMPLATE)['built_at'])
    set_comment(admin, LIVE, {'version': version, 'restored_at': now.isoformat()})


def prepare(admin_url):
    """Deja lista la base de la demo. Devuelve 'built', 'restored' o 'kept'."""
    if os.environ.get('DEMO_MODE') != 'true':
        raise RuntimeError('Esta operación borra bases: solo existe con DEMO_MODE=true')
    now = datetime.now(timezone.utc)
    version = demo_version()
    with psycopg.connect(admin_url, autocommit=True) as admin:
        # Candado de sesión: las instancias que parten juntas esperan a la primera.
        admin.execute('SELECT pg_advisory_lock(%s)', (LOCK,))
        outcome = 'restored'
        if comment(admin, TEMPLATE).get('version') != version:
            build_template(admin, admin_url, version)
            outcome = 'built'
        state = comment(admin, LIVE)
        if outcome != 'built' and state.get('version') == version and recently_used(admin_url, state, now):
            outcome = 'kept'
        else:
            restore(admin, admin_url, version, now)
        # El rol es compartido por el servidor: su clave debe coincidir con la configuración actual.
        admin.execute(sql.SQL('ALTER ROLE geocattle_app PASSWORD {}').format(
            sql.Literal(os.environ['APP_DATABASE_PASSWORD'])))
        return outcome


if __name__ == '__main__':
    if sys.argv[1:] == ['seed']:
        seed_team()
    else:
        started = time.monotonic()
        outcome = prepare(os.environ['DEMO_ADMIN_DATABASE_URL'])
        print(f'Demo: {outcome} en {time.monotonic() - started:.1f} s', file=sys.stderr)
        # La salida estándar es la URL que usará la API, con el rol restringido.
        print(app_url(os.environ['DEMO_ADMIN_DATABASE_URL'], LIVE, 'geocattle_app', os.environ['APP_DATABASE_PASSWORD']))
