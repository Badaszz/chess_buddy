import asyncio
from datetime import datetime, timedelta, timezone

import pytest
import jwt
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.errors import ApiError
from app.models import (
    AdminSettings,
    AllowedEmail,
    AppUser,
    Base,
    Game,
    LLMDailyUsage,
    QuestionEvent,
    SessionRow,
    UserGame,
)
from app.deps import link_game_to_user, touch_session
from app.usage import consume_question, mark_llm_credits_exhausted, reserve_llm_tokens


async def new_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    @event.listens_for(engine.sync_engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def test_regular_accounts_are_limited_and_counted():
    async def run():
        engine, sessions = await new_session()
        async with sessions() as db:
            db.add_all([AppUser(id="regular", email="player@gmail.com"), AdminSettings(id=1)])
            await db.commit()
            await consume_question(db, await db.get(AppUser, "regular"))
            with pytest.raises(ApiError) as err:
                await consume_question(db, await db.get(AppUser, "regular"))
            assert err.value.code == "question_rate_limited"
            assert await db.scalar(select(func.count()).select_from(QuestionEvent)) == 1
        await engine.dispose()

    asyncio.run(run())


def test_allowlisted_accounts_bypass_rate_limits_but_are_counted():
    async def run():
        engine, sessions = await new_session()
        async with sessions() as db:
            db.add_all([
                AppUser(id="admin", email="admin@gmail.com"),
                AdminSettings(id=1),
            ])
            await db.flush()
            db.add(AllowedEmail(email="admin@gmail.com", added_by="admin"))
            await db.commit()
            user = await db.get(AppUser, "admin")
            await consume_question(db, user)
            await consume_question(db, user)
            assert await db.scalar(select(func.count()).select_from(QuestionEvent)) == 2
        await engine.dispose()

    asyncio.run(run())


def test_daily_question_limit_is_five_even_outside_the_10_minute_window():
    async def run():
        engine, sessions = await new_session()
        async with sessions() as db:
            user = AppUser(id="regular", email="player@gmail.com")
            db.add_all([user, AdminSettings(id=1)])
            await db.flush()
            db.add_all([
                QuestionEvent(user_id=user.id, created_at=datetime.now(timezone.utc) - timedelta(minutes=20 * i))
                for i in range(5)
            ])
            await db.commit()
            with pytest.raises(ApiError) as err:
                await consume_question(db, user)
            assert err.value.code == "daily_question_limit"
        await engine.dispose()

    asyncio.run(run())


def test_touch_session_persists_parent_before_game_insert():
    async def run():
        engine, sessions = await new_session()
        async with sessions() as db:
            sid = "session-with-game"
            await touch_session(db, sid)
            await touch_session(db, sid)
            db.add(Game(
                id="game-id",
                session_id=sid,
                pgn="*",
                player_color="white",
                strength="casual",
                status="ongoing",
            ))
            await db.flush()
            assert await db.get(SessionRow, sid) is not None
            await db.commit()
        await engine.dispose()

    asyncio.run(run())


def test_link_game_to_user_is_safe_to_repeat():
    async def run():
        engine, sessions = await new_session()
        async with sessions() as db:
            user = AppUser(id="player", email="player@gmail.com")
            db.add_all([user, AdminSettings(id=1)])
            await touch_session(db, "session-for-link")
            db.add(Game(
                id="linked-game",
                session_id="session-for-link",
                pgn="*",
                player_color="white",
                strength="casual",
                status="ongoing",
            ))
            await db.flush()
            await link_game_to_user(db, "linked-game", user)
            await link_game_to_user(db, "linked-game", user)
            await db.commit()
            owner = await db.get(UserGame, "linked-game")
            assert owner.user_id == user.id
        await engine.dispose()

    asyncio.run(run())


def test_daily_llm_reservations_cannot_exceed_budget(monkeypatch):
    async def run():
        engine, sessions = await new_session()
        async with sessions() as db:
            db.add(AdminSettings(id=1))
            await db.commit()
            first, reason = await reserve_llm_tokens(db)
            second, reason2 = await reserve_llm_tokens(db)
            third, reason3 = await reserve_llm_tokens(db)
            assert (first, reason) == (300, None)
            assert (second, reason2) == (100, None)
            assert (third, reason3) == (0, "llm_daily_limit")
            await mark_llm_credits_exhausted(db)
            fourth, reason4 = await reserve_llm_tokens(db)
            assert (fourth, reason4) == (0, "llm_credits_exhausted")
            row = await db.get(LLMDailyUsage, datetime.now(timezone.utc).date())
            assert row.tokens_reserved == 400
            assert row.credits_exhausted
        await engine.dispose()

    monkeypatch.setattr(settings, "groq_api_key", "configured")
    monkeypatch.setattr(settings, "groq_model", "test-model")
    monkeypatch.setattr(settings, "llm_max_output_tokens", 300)
    monkeypatch.setattr(settings, "llm_daily_token_limit", 400)
    asyncio.run(run())


def test_first_google_gmail_sign_in_becomes_admin(monkeypatch):
    async def run():
        engine, sessions = await new_session()
        async with sessions() as db:
            db.add(AdminSettings(id=1))
            await db.commit()
            from app.auth import _upsert_user

            user = await _upsert_user(db, {
                "sub": "first-user",
                "email": "First.Admin@gmail.com",
                "app_metadata": {"provider": "google"},
            })
            assert user.is_admin
            assert await db.get(AllowedEmail, "first.admin@gmail.com") is not None
        await engine.dispose()

    asyncio.run(run())


def test_supabase_access_tokens_are_verified_with_pyjwt(monkeypatch):
    async def run():
        from app.auth import _claims

        payload = {
            "iss": "https://project.supabase.co/auth/v1",
            "aud": "authenticated",
            "sub": "user-1",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
        }
        token = jwt.encode(payload, "test-secret-key-with-at-least-32-bytes", algorithm="HS256")
        claims = await _claims(token)
        assert claims["sub"] == "user-1"
        with pytest.raises(ApiError) as err:
            await _claims(jwt.encode(
                {**payload, "iss": "https://wrong.example"},
                "test-secret-key-with-at-least-32-bytes",
                algorithm="HS256",
            ))
        assert err.value.code == "invalid_token"

    monkeypatch.setattr(settings, "supabase_url", "https://project.supabase.co")
    monkeypatch.setattr(settings, "supabase_jwt_secret", "test-secret-key-with-at-least-32-bytes")
    asyncio.run(run())
