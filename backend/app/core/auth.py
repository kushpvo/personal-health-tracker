import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import User

def _load_secret() -> str:
    secret = os.getenv("SECRET_KEY", "")
    placeholders = {"dev-secret-key-change-in-production", "change-me-in-production",
                    "replace-with-your-generated-key"}
    if len(secret.strip()) < 32 or secret.strip() in placeholders:
        raise RuntimeError("SECRET_KEY must be a generated secret of at least 32 characters.")
    return secret


SECRET_KEY = _load_secret()
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 15
REFRESH_TOKEN_EXPIRE_DAYS = 30
IMPERSONATION_EXPIRE_HOURS = 8


def create_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
bearer_scheme = HTTPBearer()


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def create_access_token(
    user_id: int,
    role: str,
    acting_as: Optional[int] = None,
    expire_hours: Optional[int] = None,
) -> str:
    delta = (
        timedelta(hours=expire_hours)
        if expire_hours is not None
        else timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    payload = {
        "sub": str(user_id),
        "role": role,
        "acting_as": str(acting_as) if acting_as is not None else None,
        "exp": datetime.now(timezone.utc) + delta,
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def _decode_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM], options={"require_exp": True})
        if int(payload["sub"]) <= 0:
            raise ValueError("Invalid subject")
        if payload.get("acting_as") is not None and int(payload["acting_as"]) <= 0:
            raise ValueError("Invalid target")
        return payload
    except (JWTError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        ) from exc


def _validated_user(payload: dict, db: Session) -> User:
    user = db.query(User).filter(User.id == int(payload["sub"])).first()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found or inactive")
    if payload.get("acting_as") is not None:
        if user.role != "admin":
            raise HTTPException(status_code=403, detail="Admin access required for impersonation")
        target = db.query(User).filter(User.id == int(payload["acting_as"])).first()
        if not target or not target.is_active:
            raise HTTPException(status_code=401, detail="Impersonation target not found or inactive")
    return user


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    payload = _decode_token(credentials.credentials)
    return _validated_user(payload, db)


def get_admin_user(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return current_user


def get_effective_user_id(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> int:
    payload = _decode_token(credentials.credentials)
    user = _validated_user(payload, db)
    acting_as = payload.get("acting_as")
    return int(acting_as) if acting_as else user.id
