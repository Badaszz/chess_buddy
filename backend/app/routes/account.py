import re
from datetime import timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import admin_user, current_user, email_is_allowed
from ..db import get_db, insert_if_absent
from ..errors import ApiError
from ..models import AdminSettings, AllowedEmail, AppUser, QuestionEvent
from ..usage import account_stats, game_stats, llm_status

router = APIRouter(tags=["accounts"])


class AllowlistModeIn(BaseModel):
    allowlist_only: bool


class AllowedEmailIn(BaseModel):
    email: str = Field(min_length=8, max_length=320)


@router.get("/account")
async def get_account(user: AppUser = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return await account_stats(db, user)


@router.get("/admin/dashboard")
async def admin_dashboard(
    _: AppUser = Depends(admin_user),
    db: AsyncSession = Depends(get_db),
):
    users = (await db.execute(select(AppUser).order_by(AppUser.created_at))).scalars().all()
    rows = []
    for user in users:
        question_count = await db.scalar(select(func.count()).select_from(QuestionEvent).where(
            QuestionEvent.user_id == user.id
        ))
        stats = await game_stats(db, user.id)
        created_at = user.created_at
        last_seen_at = user.last_seen_at
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        if last_seen_at.tzinfo is None:
            last_seen_at = last_seen_at.replace(tzinfo=timezone.utc)
        rows.append({
            "user_id": user.id,
            "email": user.email,
            "is_admin": user.is_admin,
            "unlimited": await email_is_allowed(db, user.email),
            "created_at": created_at.astimezone(timezone.utc).isoformat(),
            "last_seen_at": last_seen_at.astimezone(timezone.utc).isoformat(),
            "questions_asked": int(question_count or 0),
            **stats,
        })
    allowed = (await db.execute(select(AllowedEmail).order_by(AllowedEmail.email))).scalars().all()
    options = await db.get(AdminSettings, 1)
    return {
        "allowlist_only": options.allowlist_only,
        "users": rows,
        "allowed_emails": [item.email for item in allowed],
        "llm": await llm_status(db),
    }


@router.put("/admin/settings")
async def update_admin_settings(
    body: AllowlistModeIn,
    _: AppUser = Depends(admin_user),
    db: AsyncSession = Depends(get_db),
):
    options = await db.get(AdminSettings, 1)
    if options is None:
        raise ApiError(503, "database_not_initialized", "The account database is not initialized")
    options.allowlist_only = body.allowlist_only
    await db.commit()
    return {"allowlist_only": options.allowlist_only}


@router.post("/admin/allowed-emails", status_code=201)
async def add_allowed_email(
    body: AllowedEmailIn,
    admin: AppUser = Depends(admin_user),
    db: AsyncSession = Depends(get_db),
):
    email = str(body.email).strip().lower()
    if not re.fullmatch(r"[^@\s]+@gmail\.com", email):
        raise ApiError(422, "gmail_required", "Only @gmail.com addresses can be added to the unlimited list")
    await db.execute(insert_if_absent(
        db, AllowedEmail, {"email": email, "added_by": admin.id}, ["email"]
    ))
    await db.commit()
    return {"email": email}


@router.delete("/admin/allowed-emails/{email}")
async def remove_allowed_email(
    email: str,
    admin: AppUser = Depends(admin_user),
    db: AsyncSession = Depends(get_db),
):
    normalized = email.strip().lower()
    if normalized == admin.email:
        raise ApiError(409, "admin_allowlist_required", "The administrator's unlimited Gmail account cannot be removed")
    entry = await db.get(AllowedEmail, normalized)
    if entry is None:
        raise ApiError(404, "not_found", "Allowed Gmail account not found")
    await db.delete(entry)
    await db.commit()
    return {"email": normalized}
