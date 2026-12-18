from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..config import get_settings
from ..db import get_db
from ..deps import get_current_user
from ..models import User
from ..schemas import LoginIn, RegisterIn, TokenOut, UserOut, UserPatch
from ..security import create_access_token, hash_password, new_calendar_token, verify_password

router = APIRouter(tags=["auth"])

_DUMMY_HASH = hash_password("not-a-real-password")  # login on unknown emails takes the same time as a wrong password


def _check_tz(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, f"Unknown timezone {name!r}; use an IANA name like 'Asia/Kolkata'")
    return name


@router.post("/auth/register", response_model=TokenOut, status_code=201)
def register(body: RegisterIn, db: Session = Depends(get_db)):
    settings = get_settings()
    email = body.email.strip().lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "Email already registered")
    user = User(
        email=email,
        name=body.name.strip(),
        password_hash=hash_password(body.password),
        timezone=_check_tz(body.timezone) if body.timezone else settings.default_timezone,
        consent_recording=body.consent_recording,
        keep_audio=settings.default_keep_audio,
        calendar_token=new_calendar_token(),
    )
    db.add(user)
    db.commit()
    return TokenOut(access_token=create_access_token(user.id), user=UserOut.model_validate(user))


@router.post("/auth/login", response_model=TokenOut)
def login(body: LoginIn, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email.strip().lower()))
    ok = verify_password(body.password, user.password_hash if user else _DUMMY_HASH)
    if not user or not ok:
        raise HTTPException(401, "Wrong email or password")
    return TokenOut(access_token=create_access_token(user.id), user=UserOut.model_validate(user))


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user


@router.patch("/me", response_model=UserOut)
def update_me(body: UserPatch, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    data = body.model_dump(exclude_unset=True)
    if "timezone" in data and data["timezone"]:
        data["timezone"] = _check_tz(data["timezone"])
    for k, v in data.items():
        if v is not None:
            setattr(user, k, v)
    db.commit()
    return user
