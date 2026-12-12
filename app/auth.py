"""Authentication: passwords, access tokens, refresh tokens, API keys.

Passwords are argon2id (argon2-cffi; passlib is not installed, so we use the
library directly and skip a layer that only wraps it).

Access tokens are short-lived HS256 JWTs. Refresh tokens are opaque 384-bit
random strings stored only as SHA-256 hashes, grouped into a family: every
refresh rotates the token, and presenting an already-rotated token revokes the
whole family, because that is what a stolen token looks like.

API keys look like `lk_<prefix>_<secret>`. Only the hash is stored; the prefix
is an index so verification does not scan every key.
"""
import hashlib
import hmac
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHash, VerificationError, VerifyMismatchError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import ApiKey, RefreshToken, User, new_id
from .roles import ADMIN, AUDITOR, CUSTOMER, ROLES, SCOPES_FOR_ROLE

APP_ENV = lambda: os.environ.get("APP_ENV", "development").strip().lower()  # noqa: E731

DEV_JWT_SECRET = "dev-only-insecure-secret-change-me-0123456789"
JWT_ALG = "HS256"
JWT_ISSUER = "ledgerline"
JWT_AUDIENCE = "ledgerline-api"


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def access_ttl_seconds() -> int:
    return _int_env("ACCESS_TOKEN_TTL_SECONDS", 900)


def refresh_ttl_seconds() -> int:
    return _int_env("REFRESH_TOKEN_TTL_SECONDS", 30 * 24 * 3600)


def max_failed_logins() -> int:
    return _int_env("MAX_FAILED_LOGINS", 5)


def lockout_seconds() -> int:
    return _int_env("LOCKOUT_SECONDS", 900)


def jwt_secret() -> str:
    return os.environ.get("JWT_SECRET") or DEV_JWT_SECRET


class AuthError(Exception):
    """Authentication failed. `code` is machine readable and safe to return."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


class ConfigError(RuntimeError):
    pass


def enforce_production_settings() -> None:
    """Refuse to boot a production deployment with development defaults.

    Called at import time by app.main, so a misconfigured container fails at
    startup instead of quietly running with a known secret or demo data.
    """
    if APP_ENV() != "production":
        return
    secret = os.environ.get("JWT_SECRET", "")
    problems = []
    if not secret:
        problems.append("JWT_SECRET is not set")
    elif secret == DEV_JWT_SECRET or "change-me" in secret:
        problems.append("JWT_SECRET is the development default")
    elif len(secret) < 32:
        problems.append("JWT_SECRET is shorter than 32 characters")
    if os.environ.get("DEMO_MODE", "0") != "0":
        problems.append("DEMO_MODE must be 0 in production")
    if problems:
        raise ConfigError("refusing to start: " + "; ".join(problems))


# ------------------------------------------------------------------ passwords

_hasher = PasswordHasher()  # argon2id, library defaults (3 passes, 64 MiB)


def hash_password(password: str) -> str:
    if len(password) < 10:
        raise ValueError("password must be at least 10 characters")
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHash):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHash:
        return True


# --------------------------------------------------------------------- users

def create_user(db: Session, email: str, password: str, role: str = CUSTOMER) -> User:
    if role not in ROLES:
        raise ValueError(f"unknown role: {role}")
    email = email.strip().lower()
    if db.execute(select(User.id).where(User.email == email)).first():
        raise ValueError(f"user already exists: {email}")
    user = User(id=new_id(), email=email, password_hash=hash_password(password), role=role)
    db.add(user)
    db.commit()
    return user


def find_user(db: Session, email: str) -> User | None:
    return db.execute(select(User).where(User.email == email.strip().lower())).scalar_one_or_none()


# A fixed hash so a login for an unknown address costs the same as a real one.
_DUMMY_HASH = _hasher.hash("not-a-real-password")


def authenticate(db: Session, email: str, password: str) -> User:
    """Verify credentials, counting failures and locking out after too many.

    Raises AuthError with one of: invalid_credentials, account_locked,
    account_disabled. The message never says whether the address exists.
    """
    user = find_user(db, email)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if user is None:
        verify_password(_DUMMY_HASH, password)
        raise AuthError("invalid_credentials", "invalid email or password")

    if user.locked_until and user.locked_until > now:
        raise AuthError("account_locked", "too many failed attempts, try again later")
    if not user.is_active:
        raise AuthError("account_disabled", "this account is disabled")

    if not verify_password(user.password_hash, password):
        user.failed_logins = int(user.failed_logins or 0) + 1
        if user.failed_logins >= max_failed_logins():
            user.locked_until = now + timedelta(seconds=lockout_seconds())
            user.failed_logins = 0
            db.commit()
            raise AuthError("account_locked", "too many failed attempts, try again later")
        db.commit()
        raise AuthError("invalid_credentials", "invalid email or password")

    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    db.commit()
    return user


# -------------------------------------------------------------------- tokens

def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def issue_access_token(user: User) -> tuple[str, int]:
    ttl = access_ttl_seconds()
    now = datetime.now(timezone.utc)
    claims = {
        "sub": user.id,
        "email": user.email,
        "role": user.role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, jwt_secret(), algorithm=JWT_ALG), ttl


def decode_access_token(token: str) -> dict:
    try:
        return jwt.decode(token, jwt_secret(), algorithms=[JWT_ALG],
                          audience=JWT_AUDIENCE, issuer=JWT_ISSUER,
                          options={"require": ["exp", "sub"]})
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("token_expired", "access token expired") from exc
    except jwt.PyJWTError as exc:
        raise AuthError("invalid_token", "invalid access token") from exc


def _new_refresh_row(db: Session, user: User, family_id: str,
                     user_agent: str = "") -> tuple[str, RefreshToken]:
    plain = secrets.token_urlsafe(48)
    row = RefreshToken(
        id=new_id(),
        user_id=user.id,
        family_id=family_id,
        token_hash=_sha256(plain),
        expires_at=datetime.now(timezone.utc).replace(tzinfo=None)
        + timedelta(seconds=refresh_ttl_seconds()),
        user_agent=(user_agent or "")[:200],
    )
    db.add(row)
    db.flush()  # sessions run with autoflush=False
    return plain, row


def issue_tokens(db: Session, user: User, user_agent: str = "") -> dict:
    access, ttl = issue_access_token(user)
    family_id = uuid.uuid4().hex
    refresh, _row = _new_refresh_row(db, user, family_id, user_agent)
    db.commit()
    return {
        "access_token": access,
        "token_type": "bearer",
        "expires_in": ttl,
        "refresh_token": refresh,
        "user": {"id": user.id, "email": user.email, "role": user.role},
    }


def revoke_family(db: Session, family_id: str) -> int:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = db.execute(select(RefreshToken).where(RefreshToken.family_id == family_id,
                                                 RefreshToken.revoked_at.is_(None))).scalars()
    count = 0
    for row in rows:
        row.revoked_at = now
        count += 1
    return count


def rotate_refresh(db: Session, refresh_plain: str, user_agent: str = "") -> dict:
    """Exchange a refresh token for a new pair, rotating the old one.

    Presenting a token that was already rotated means someone else has a copy:
    the whole family is revoked and the caller gets refresh_reuse.
    """
    row = db.execute(select(RefreshToken).where(
        RefreshToken.token_hash == _sha256(refresh_plain))).scalar_one_or_none()
    if row is None:
        raise AuthError("invalid_refresh", "unknown refresh token")
    if row.revoked_at is not None:
        if row.replaced_by:
            revoke_family(db, row.family_id)
            db.commit()
            raise AuthError("refresh_reuse", "refresh token reuse detected, session revoked")
        raise AuthError("invalid_refresh", "refresh token revoked")
    if row.expires_at <= datetime.now(timezone.utc).replace(tzinfo=None):
        raise AuthError("refresh_expired", "refresh token expired")

    user = db.get(User, row.user_id)
    if user is None or not user.is_active:
        raise AuthError("account_disabled", "this account is disabled")

    plain, new_row = _new_refresh_row(db, user, row.family_id, user_agent)
    row.revoked_at = datetime.now(timezone.utc).replace(tzinfo=None)
    row.replaced_by = new_row.id
    db.commit()
    access, ttl = issue_access_token(user)
    return {
        "access_token": access,
        "token_type": "bearer",
        "expires_in": ttl,
        "refresh_token": plain,
        "user": {"id": user.id, "email": user.email, "role": user.role},
    }


def logout(db: Session, refresh_plain: str) -> bool:
    row = db.execute(select(RefreshToken).where(
        RefreshToken.token_hash == _sha256(refresh_plain))).scalar_one_or_none()
    if row is None:
        return False
    revoke_family(db, row.family_id)
    db.commit()
    return True


# ------------------------------------------------------------------ api keys

API_KEY_PREFIX = "lk"


def create_api_key(db: Session, user: User, name: str, scopes: list[str]) -> tuple[ApiKey, str]:
    allowed = SCOPES_FOR_ROLE.get(user.role, frozenset())
    wanted = {s.strip() for s in scopes if s.strip()} or {"read"}
    unknown = wanted - allowed
    if unknown:
        raise ValueError(f"scopes not allowed for role {user.role}: {sorted(unknown)}")
    prefix = secrets.token_hex(4)
    # hex, not token_urlsafe: the key is parsed by splitting on "_", and
    # url-safe base64 can itself contain underscores.
    secret = secrets.token_hex(24)
    plain = f"{API_KEY_PREFIX}_{prefix}_{secret}"
    row = ApiKey(id=new_id(), user_id=user.id, name=name[:80], prefix=prefix,
                 key_hash=_sha256(plain), scopes=" ".join(sorted(wanted)))
    db.add(row)
    db.commit()
    return row, plain


def resolve_api_key(db: Session, plain: str) -> tuple[User, ApiKey, frozenset[str]]:
    parts = plain.split("_", 2)
    if len(parts) != 3 or parts[0] != API_KEY_PREFIX:
        raise AuthError("invalid_api_key", "malformed api key")
    prefix = parts[1]
    row = db.execute(select(ApiKey).where(ApiKey.prefix == prefix,
                                          ApiKey.revoked_at.is_(None))).scalar_one_or_none()
    if row is None or not hmac.compare_digest(row.key_hash, _sha256(plain)):
        raise AuthError("invalid_api_key", "unknown api key")
    user = db.get(User, row.user_id)
    if user is None or not user.is_active:
        raise AuthError("account_disabled", "this account is disabled")
    row.last_used_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    return user, row, frozenset(row.scopes.split()) if row.scopes else frozenset()


def revoke_api_key(db: Session, key_id: str, user_id: str | None = None) -> bool:
    row = db.get(ApiKey, key_id)
    if row is None or (user_id is not None and row.user_id != user_id):
        return False
    row.revoked_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    return True


__all__ = [
    "ADMIN", "AUDITOR", "CUSTOMER", "AuthError", "ConfigError", "authenticate",
    "create_api_key", "create_user", "decode_access_token", "enforce_production_settings",
    "hash_password", "issue_tokens", "logout", "resolve_api_key", "revoke_api_key",
    "rotate_refresh", "verify_password",
]
