from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..models import Device, User
from ..schemas import DeviceCreate, DeviceCreated, DeviceOut
from ..security import hash_token, new_device_token

router = APIRouter(prefix="/devices", tags=["devices"])


@router.post("", response_model=DeviceCreated, status_code=201)
def register_device(body: DeviceCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Pair a pendant. The token is returned once: flash it into the pendant's config."""
    token = new_device_token()
    device = Device(user_id=user.id, name=body.name.strip() or "KognitPod", token_hash=hash_token(token))
    db.add(device)
    db.commit()
    return DeviceCreated(**DeviceOut.model_validate(device).model_dump(), token=token)


@router.get("", response_model=list[DeviceOut])
def list_devices(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return db.scalars(select(Device).where(Device.user_id == user.id).order_by(Device.created_at)).all()


@router.delete("/{device_id}", status_code=204)
def revoke_device(device_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Lost your pendant? Revoke it here and its token stops working immediately."""
    device = db.get(Device, device_id)
    if not device or device.user_id != user.id:
        raise HTTPException(404, "Device not found")
    db.delete(device)
    db.commit()
