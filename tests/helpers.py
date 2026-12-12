"""Shared test helpers: create a user and get a token for them."""
from app import auth
from app.db import SessionLocal

PASSWORD = "test-password-123"


def make_user(email: str, role: str = "customer", password: str = PASSWORD):
    db = SessionLocal()
    try:
        user = auth.create_user(db, email, password, role)
        token, _ = auth.issue_access_token(user)
        return user, token
    finally:
        db.close()


def auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def make_client_user(client, email: str, role: str = "customer"):
    """Create a user directly and return (user, headers) for the API."""
    user, token = make_user(email, role)
    return user, auth_headers(token)
