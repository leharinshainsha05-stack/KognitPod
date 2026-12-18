from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from .models import Device, User
from .security import DEVICE_PREFIX, decode_access_token, hash_token
from .timeutil import utcnow

_bearer_scheme = HTTPBearer(auto_error=False)

@dataclass
class Actor:
    user: User
    device: Device | None = None


def resolve_token(db: Session, token: str | None) -> Actor | None:
    """JWT (user) or kpd_ device token -> Actor. Shared by REST and WebSocket auth."""
    if not token:
        return None
    if token.startswith(DEVICE_PREFIX):
        device = db.scalar(select(Device).where(Device.token_hash == hash_token(token)))
        if device is None:
            return None
        device.last_seen_at = utcnow()
        db.commit()
        user = db.get(User, device.user_id)
        return Actor(user=user, device=device) if user else None
    user_id = decode_access_token(token)
    user = db.get(User, user_id) if user_id else None
    return Actor(user=user) if user else None


def _bearer(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> str | None:
    if creds is not None and creds.credentials:
        return creds.credentials.strip()
    return request.headers.get("x-device-token")


def get_actor(
    token: str | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> Actor:
    """Accepts a user JWT or a pendant device token."""
    actor = resolve_token(db, token)
    if actor is None:
        raise HTTPException(401, "Invalid or missing credentials", headers={"WWW-Authenticate": "Bearer"})
    return actor


def get_current_user(actor: Actor = Depends(get_actor)) -> User:
    """User-only endpoints: device tokens are rejected so a lost pendant cannot read notes."""
    if actor.device is not None:
        raise HTTPException(403, "This endpoint is not available to device tokens")
    return actor.user


async def raw_body(request: Request) -> bytes:
    return await request.body()
