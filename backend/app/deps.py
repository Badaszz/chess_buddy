from datetime import datetime, timezone

from fastapi import Depends, Header, Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .db import get_db, insert_if_absent
from .engine import EngineManager
from .errors import ApiError
from .models import AppUser, Game, SessionRow, UserGame


async def session_id(x_session_id: str = Header(..., min_length=8, max_length=64,
                                                pattern=r"^[A-Za-z0-9_-]+$")) -> str:
    return x_session_id


def get_engine(request: Request) -> EngineManager:
    return request.app.state.engine


async def get_game(
    db: AsyncSession,
    game_id: str,
    sid: str,
    user: AppUser | None = None,
    lock: bool = False,
) -> Game:
    statement = select(Game).where(Game.id == game_id)
    if lock:
        statement = statement.with_for_update()
    g = (await db.execute(statement)).scalar_one_or_none()
    if g is None or g.session_id != sid:
        raise ApiError(404, "not_found", "Game not found")
    owner = await db.get(UserGame, game_id)
    if owner is not None and (user is None or owner.user_id != user.id):
        raise ApiError(404, "not_found", "Game not found")
    return g


async def touch_session(db: AsyncSession, sid: str):
    last_seen_at = datetime.now(timezone.utc)
    await db.execute(insert_if_absent(
        db, SessionRow, {"id": sid, "last_seen_at": last_seen_at}, ["id"]
    ))
    await db.execute(
        update(SessionRow).where(SessionRow.id == sid).values(last_seen_at=last_seen_at)
    )
    await db.flush()


async def link_game_to_user(db: AsyncSession, game_id: str, user: AppUser | None):
    if user is None:
        return
    await db.execute(insert_if_absent(
        db, UserGame, {"game_id": game_id, "user_id": user.id}, ["game_id"]
    ))
