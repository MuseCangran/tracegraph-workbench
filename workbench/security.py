"""Revocable cookie sessions and server-derived knowledge-base membership."""

import hashlib
import hmac
import secrets
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select

from .storage.schema import AuthSession, Membership, User, utcnow

COOKIE_NAME = "graphrag_session"


def password_hash(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), bytes.fromhex(salt), 600_000
    )
    return f"pbkdf2_sha256$600000${salt}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    algorithm, iterations, salt, expected = encoded.split("$")
    if algorithm != "pbkdf2_sha256":
        return False
    actual = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), bytes.fromhex(salt), int(iterations)
    ).hex()
    return hmac.compare_digest(actual, expected)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_session(db, user: User, hours: int) -> str:
    token = secrets.token_urlsafe(32)
    db.add(
        AuthSession(
            token_hash=token_hash(token),
            user_id=user.id,
            expires_at=utcnow() + timedelta(hours=hours),
        )
    )
    return token


def current_user(db, token: str | None) -> User:
    if not token:
        raise HTTPException(401, "请先登录")
    user = db.scalar(
        select(User)
        .join(AuthSession, User.id == AuthSession.user_id)
        .where(
            AuthSession.token_hash == token_hash(token),
            AuthSession.expires_at > utcnow(),
            User.disabled.is_(False),
        )
    )
    if user is None:
        raise HTTPException(401, "登录已过期或已撤销")
    return user


def membership(
    db, user_id: str, kb_id: str, write: bool = False, admin: bool = False
) -> Membership:
    row = db.scalar(
        select(Membership)
        .where(Membership.kb_id == kb_id, Membership.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise HTTPException(404, "知识库不存在或无权访问")
    if admin and row.role != "admin" or write and row.role == "reader":
        raise HTTPException(403, "当前角色没有操作权限")
    return row
