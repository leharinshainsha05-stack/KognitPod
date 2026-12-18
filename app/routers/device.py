"""Endpoints the pendant calls about itself (device token only)."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..deps import Actor, get_actor
from ..schemas import DeviceHello, DeviceOut, HeartbeatIn
from ..timeutil import utcnow

router = APIRouter(prefix="/device", tags=["pendant"])


def _device_actor(actor: Actor = Depends(get_actor)) -> Actor:
    if actor.device is None:
        raise HTTPException(403, "This endpoint needs a device token")
    return actor


@router.get("/hello", response_model=DeviceHello)
def hello(actor: Actor = Depends(_device_actor)):
    """Call after every Wi-Fi connect: gives the pendant the real time (no RTC needed), whether it may record,
    and the recommended capture settings."""
    return DeviceHello(
        server_time=utcnow(),
        consent_recording=actor.user.consent_recording,
        user_timezone=actor.user.timezone,
        recommended={
            "chunk_seconds": 20,
            "fmt": "ima_adpcm",
            "sample_rate": 16000,
            "tracks": ["teacher", "student"],
            "max_chunk_bytes": get_settings().max_chunk_bytes,
        },
    )


@router.post("/heartbeat", response_model=DeviceOut)
def heartbeat(body: HeartbeatIn, actor: Actor = Depends(_device_actor), db: Session = Depends(get_db)):
    """Battery and firmware report so the app can warn 'your pendant is at 12 %'."""
    d = actor.device
    if body.battery_pct is not None:
        d.battery_pct = body.battery_pct
        d.battery_reported_at = utcnow()
    if body.firmware is not None:
        d.firmware = body.firmware
    db.commit()
    return d
