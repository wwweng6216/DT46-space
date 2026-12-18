from datetime import UTC, datetime, timedelta

import jwt
from fastapi import HTTPException

from app.core.config import Settings


def issue_token(settings: Settings, user_id: int) -> str:
    expires = datetime.now(UTC) + timedelta(hours=settings.JWT_EXPIRE_HOURS)
    return jwt.encode(
        {"sub": str(user_id), "exp": expires, "aud": settings.FEISHU_APP_ID},
        settings.JWT_SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )


def verify_token(settings: Settings, token: str) -> int:
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            audience=settings.FEISHU_APP_ID,
            options={"require": ["sub", "exp", "aud"]},
        )
        return int(payload["sub"])
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise HTTPException(401, "登录凭证无效或已过期") from exc
