from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .db import insert_if_absent
from .errors import ApiError
from .models import (
    AllowedEmail,
    AppUser,
    Game,
    LLMDailyUsage,
    QuestionEvent,
    UserGame,
)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_day() -> date:
    return utc_now().date()


async def is_unlimited(db: AsyncSession, user: AppUser) -> bool:
    return await db.get(AllowedEmail, user.email.lower()) is not None


async def question_counts(db: AsyncSession, user_id: str) -> tuple[int, int]:
    now = utc_now()
    day_start = datetime.combine(now.date(), time.min, tzinfo=timezone.utc)
    recent = await db.scalar(select(func.count()).select_from(QuestionEvent).where(
        QuestionEvent.user_id == user_id,
        QuestionEvent.created_at >= now - timedelta(minutes=10),
    ))
    daily = await db.scalar(select(func.count()).select_from(QuestionEvent).where(
        QuestionEvent.user_id == user_id,
        QuestionEvent.created_at >= day_start,
    ))
    return int(recent or 0), int(daily or 0)


async def consume_question(db: AsyncSession, user: AppUser) -> None:
    if not await is_unlimited(db, user):
        await db.execute(select(AppUser).where(AppUser.id == user.id).with_for_update())
        recent, daily = await question_counts(db, user.id)
        if daily >= 5:
            midnight = datetime.combine(utc_now().date() + timedelta(days=1), time.min, tzinfo=timezone.utc)
            retry = max(1, int((midnight - utc_now()).total_seconds()))
            raise ApiError(429, "daily_question_limit", "Daily question limit reached (5 questions per UTC day)",
                           {"Retry-After": str(retry)})
        if recent >= 1:
            last = await db.scalar(select(func.max(QuestionEvent.created_at)).where(
                QuestionEvent.user_id == user.id,
                QuestionEvent.created_at >= utc_now() - timedelta(minutes=10),
            ))
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            retry = max(1, int(((last + timedelta(minutes=10)) - utc_now()).total_seconds()))
            raise ApiError(429, "question_rate_limited", "You can ask one question every 10 minutes",
                           {"Retry-After": str(retry)})
    db.add(QuestionEvent(user_id=user.id))
    await db.commit()


async def llm_status(db: AsyncSession) -> dict:
    row = await db.get(LLMDailyUsage, utc_day())
    used = row.tokens_reserved if row else 0
    exhausted = bool(row and row.credits_exhausted)
    configured = bool(
        settings.coach_enabled and settings.groq_api_key and settings.groq_model
        and settings.llm_max_output_tokens > 0 and settings.llm_daily_token_limit > 0
    )
    remaining = max(0, settings.llm_daily_token_limit - used)
    reason = None
    if exhausted:
        reason = "llm_credits_exhausted"
    elif not configured:
        reason = "llm_disabled"
    elif remaining <= 0:
        reason = "llm_daily_limit"
    return {
        "available": reason is None,
        "reason": reason,
        "tokens_reserved_today": used,
        "daily_token_limit": settings.llm_daily_token_limit,
        "max_output_tokens": settings.llm_max_output_tokens,
    }


async def reserve_llm_tokens(db: AsyncSession) -> tuple[int, str | None]:
    status = await llm_status(db)
    if not status["available"]:
        return 0, status["reason"]

    today = utc_day()
    await db.execute(insert_if_absent(
        db,
        LLMDailyUsage,
        {"day": today, "tokens_reserved": 0, "credits_exhausted": False},
        ["day"],
    ))
    row = (await db.execute(
        select(LLMDailyUsage).where(LLMDailyUsage.day == today).with_for_update()
    )).scalar_one()
    remaining = max(0, settings.llm_daily_token_limit - row.tokens_reserved)
    if row.credits_exhausted:
        return 0, "llm_credits_exhausted"
    if remaining <= 0:
        return 0, "llm_daily_limit"
    tokens = min(settings.llm_max_output_tokens, remaining)
    row.tokens_reserved += tokens
    await db.commit()
    return tokens, None


async def mark_llm_credits_exhausted(db: AsyncSession) -> None:
    today = utc_day()
    await db.execute(insert_if_absent(
        db,
        LLMDailyUsage,
        {"day": today, "tokens_reserved": 0, "credits_exhausted": True},
        ["day"],
    ))
    row = (await db.execute(
        select(LLMDailyUsage).where(LLMDailyUsage.day == today).with_for_update()
    )).scalar_one()
    row.credits_exhausted = True
    await db.commit()


async def game_stats(db: AsyncSession, user_id: str) -> dict:
    games = (await db.execute(
        select(Game).join(UserGame, UserGame.game_id == Game.id).where(UserGame.user_id == user_id)
    )).scalars().all()
    wins = losses = draws = 0
    for game in games:
        if game.status == "ongoing":
            continue
        if game.winner is None:
            draws += 1
        elif game.winner == game.player_color:
            wins += 1
        else:
            losses += 1
    completed = wins + losses + draws
    return {
        "games_played": len(games),
        "completed_games": completed,
        "wins": wins,
        "losses": losses,
        "draws": draws,
        "win_rate": round(wins * 100 / completed, 1) if completed else None,
        "loss_rate": round(losses * 100 / completed, 1) if completed else None,
        "draw_rate": round(draws * 100 / completed, 1) if completed else None,
    }


async def account_stats(db: AsyncSession, user: AppUser) -> dict:
    _, daily = await question_counts(db, user.id)
    unlimited = await is_unlimited(db, user)
    return {
        "user_id": user.id,
        "email": user.email,
        "is_admin": user.is_admin,
        "unlimited": unlimited,
        "questions_today": daily,
        "questions_per_10_minutes": None if unlimited else 1,
        "daily_question_limit": None if unlimited else 5,
        **(await game_stats(db, user.id)),
        "llm": await llm_status(db),
    }
