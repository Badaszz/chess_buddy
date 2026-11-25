from datetime import datetime, timezone
import asyncio
from functools import lru_cache
from urllib.error import URLError

import jwt
from fastapi import Depends, Header
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .db import get_db
from .errors import ApiError
from .models import AdminSettings, AllowedEmail, AppUser


@lru_cache(maxsize=1)
def _jwks_client() -> PyJWKClient:
    return PyJWKClient(f"{settings.supabase_url.rstrip('/')}/auth/v1/.well-known/jwks.json")


async def _claims(token: str) -> dict:
    try:
        header = jwt.get_unverified_header(token)
        algorithm = header.get("alg")
        if algorithm not in {"HS256", "RS256", "ES256"}:
            raise ApiError(401, "invalid_token", "Sign in again to continue",
                           {"WWW-Authenticate": "Bearer"})
        if not settings.supabase_url:
            raise ApiError(503, "auth_not_configured", "Supabase JWT verification is not configured")
        issuer = f"{settings.supabase_url.rstrip('/')}/auth/v1"
        if algorithm == "HS256":
            if not settings.supabase_jwt_secret:
                raise ApiError(503, "auth_not_configured", "Supabase JWT verification is not configured")
            key = settings.supabase_jwt_secret
        else:
            signing_key = await asyncio.to_thread(_jwks_client().get_signing_key_from_jwt, token)
            key = signing_key.key
        return jwt.decode(
            token,
            key,
            algorithms=[algorithm],
            audience="authenticated",
            issuer=issuer,
        )
    except ApiError:
        raise
    except jwt.InvalidTokenError as exc:
        raise ApiError(401, "invalid_token", "Sign in again to continue",
                       {"WWW-Authenticate": "Bearer"}) from exc
    except (PyJWKClientError, URLError, OSError, TimeoutError) as exc:
        raise ApiError(503, "auth_unavailable", "Could not verify the sign-in token") from exc


async def _upsert_user(db: AsyncSession, claims: dict) -> AppUser:
    app_metadata = claims.get("app_metadata")
    if not isinstance(app_metadata, dict) or app_metadata.get("provider") != "google":
        raise ApiError(403, "google_sign_in_required", "Sign in with Google to continue")
    user_id, email = claims.get("sub"), claims.get("email")
    if not isinstance(user_id, str) or not isinstance(email, str) or not email.strip():
        raise ApiError(401, "invalid_token", "The sign-in token has no user email",
                       {"WWW-Authenticate": "Bearer"})
    email = email.strip().lower()
    user = await db.get(AppUser, user_id)
    if user is None:
        admin_settings = (await db.execute(
            select(AdminSettings).where(AdminSettings.id == 1).with_for_update()
        )).scalar_one_or_none()
        if admin_settings is None:
            raise ApiError(503, "database_not_initialized", "The account database is not initialized")
        user = await db.get(AppUser, user_id)
        if user is None:
            user = AppUser(id=user_id, email=email)
            first_admin = False
            if admin_settings.admin_user_id is None and email.endswith("@gmail.com"):
                user.is_admin = True
                admin_settings.admin_user_id = user_id
                first_admin = True
            db.add(user)
            await db.flush()
            if first_admin:
                db.add(AllowedEmail(email=email, added_by=user_id))
        else:
            user.email = email
            user.last_seen_at = datetime.now(timezone.utc)
    else:
        user.email = email
        user.last_seen_at = datetime.now(timezone.utc)
    await db.commit()
    return user


async def email_is_allowed(db: AsyncSession, email: str) -> bool:
    return await db.get(AllowedEmail, email.lower()) is not None


async def optional_current_user(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> AppUser | None:
    user = None
    if authorization is not None:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise ApiError(401, "invalid_token", "Use a valid bearer token",
                           {"WWW-Authenticate": "Bearer"})
        user = await _upsert_user(db, await _claims(token))

    if user is None:
        admin_settings = await db.get(AdminSettings, 1)
        if admin_settings and admin_settings.allowlist_only:
            raise ApiError(401, "sign_in_required", "Sign in with an allowed Gmail account to use Chess Buddy",
                           {"WWW-Authenticate": "Bearer"})
    elif (admin_settings := await db.get(AdminSettings, 1)) and admin_settings.allowlist_only:
        if not await email_is_allowed(db, user.email):
            raise ApiError(403, "account_not_allowed", "This Gmail account is not on the allowed list")
    return user


async def current_user(user: AppUser | None = Depends(optional_current_user)) -> AppUser:
    if user is None:
        raise ApiError(401, "sign_in_required", "Sign in with Google to continue",
                       {"WWW-Authenticate": "Bearer"})
    return user


async def admin_user(user: AppUser = Depends(current_user)) -> AppUser:
    if not user.is_admin:
        raise ApiError(403, "admin_required", "Administrator access is required")
    return user
