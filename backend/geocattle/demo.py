"""Ingreso sin contraseña y collares en movimiento para la demo pública.

Solo se usa con DEMO_MODE=true, que exige APP_ENV=simulation. En cualquier otra
instalación la ruta de ingreso no se monta.
"""
import logging
import math
import random
import signal
import threading
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, text

from .db import SessionLocal, get_db
from .domain import ingest
from .mirror_policy import mirror_write
from .models import User, utcnow
from .schemas import TelemetryIn
from .settings import settings
from .v3_auth import issue_session

ACCOUNTS = {
    'owner': 'demo@geocattle.local',
    'worker': 'trabajador@geocattle.local',
    'veterinarian': 'veterinario@geocattle.local',
}
PULSE_SECONDS = 15
PULSE_DEVICES = 6
PULSE_LOCK = 804193820
STEP_DEGREES = 0.00025

log = logging.getLogger('geocattle.demo')
router = APIRouter(prefix='/api/v1/auth', tags=['Demo'])


class DemoLoginIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    role: Literal['owner', 'worker', 'veterinarian']


@router.post('/demo')
@mirror_write('local')
def demo_login(body: DemoLoginIn, request: Request, response: Response, db=Depends(get_db, scope='function')):
    origin = request.headers.get('origin')
    if origin and origin not in {s.strip() for s in settings().allowed_origins.split(',')}:
        raise HTTPException(403, 'Origen no autorizado')
    user = db.scalar(select(User).where(User.username == ACCOUNTS[body.role]))
    if not user:
        raise HTTPException(503, 'La demo todavía se está preparando')
    # Un visitante con rol de dueño puede suspender las otras cuentas de la demo.
    user.active = True
    db.flush()
    return issue_session(db, user, response)


def pulse(db, session_id, now=None):
    """Envía una lectura nueva de los collares más atrasados por la vía real de ingesta."""
    now = now or utcnow()
    if not db.scalar(text('SELECT pg_try_advisory_xact_lock(:k)'), {'k': PULSE_LOCK}):
        return 0
    rows = db.execute(text("""
        SELECT d.hardware_id, t.gnss_valid, t.longitude, t.latitude, t.battery_mv,
               coalesce(ST_Covers(g.geometry, t.point), false) AS inside, ST_AsText(ST_Centroid(g.geometry)) AS centre
        FROM devices d
        JOIN telemetry t ON t.id = d.last_telemetry_id
        LEFT JOIN pasture_assignments p ON p.animal_id = t.animal_id
             AND p.valid_from <= :now AND (p.valid_to IS NULL OR p.valid_to > :now)
        LEFT JOIN geofences g ON g.id = p.geofence_id
        WHERE d.enabled AND d.last_received_at < :now
        ORDER BY d.last_received_at, d.hardware_id LIMIT :n"""), {'now': now, 'n': PULSE_DEVICES}).mappings().all()
    for row in rows:
        longitude, latitude = next_position(row)
        ingest(db, TelemetryIn(
            hardware_id=row['hardware_id'], session_id=session_id, seq=int(now.timestamp()), observed_at=now,
            longitude=longitude, latitude=latitude, gnss_valid=row['gnss_valid'],
            surface_temperature_c=round(34 + random.random() * 2, 2), activity_index=round(.4 + random.random() * .3, 2),
            battery_mv=row['battery_mv'], source='sim', quality={'simulation': True, 'scenario': 'demo_pulse'},
        ), received_at=now)
    return len(rows)


def next_position(row):
    """Camina al azar con leve tendencia al centro; quien ya está fuera se queda cerca de donde está."""
    if not row['gnss_valid']:
        return None, None
    longitude, latitude = row['longitude'], row['latitude']
    angle = random.uniform(0, 2 * math.pi)
    if not row['inside'] or not row['centre']:
        return longitude + math.cos(angle) * STEP_DEGREES / 10, latitude + math.sin(angle) * STEP_DEGREES / 10
    centre_x, centre_y = (float(value) for value in row['centre'][6:-1].split())
    return (longitude + math.cos(angle) * STEP_DEGREES + (centre_x - longitude) * .1,
            latitude + math.sin(angle) * STEP_DEGREES + (centre_y - latitude) * .1)


def main():
    if not settings().demo_mode:
        raise SystemExit('El movimiento de la demo requiere DEMO_MODE=true')
    logging.basicConfig(level=logging.INFO)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    session_id = f'demo-{uuid4()}'
    while not stop.wait(PULSE_SECONDS):
        try:
            with SessionLocal.begin() as db:
                pulse(db, session_id)
        except Exception:
            log.exception('Falló un pulso de la demo; se reintentará')


if __name__ == '__main__':
    main()
