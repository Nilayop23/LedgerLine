from pydantic import BaseModel, ConfigDict, Field


class AccountCreate(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [
        {"name": "Aarav Sharma", "currency": "INR", "is_system": False}]})

    name: str = Field(min_length=1, max_length=120)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    is_system: bool = False


class AccountOut(BaseModel):
    id: str
    name: str
    currency: str
    is_system: bool
    balance: int


class TransferCreate(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [
        {"from_account_id": "6f1c...", "to_account_id": "9a02...", "amount": 45000,
         "idempotency_key": "rent-2026-03", "description": "Rent share"}]})

    from_account_id: str
    to_account_id: str
    amount: int = Field(gt=0, description="minor units, e.g. paise")
    idempotency_key: str = Field(min_length=1, max_length=160)
    description: str = ""


class HoldCreate(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [
        {"from_account_id": "6f1c...", "to_account_id": "9a02...", "amount": 50000,
         "idempotency_key": "hotel-pre-auth-1", "ttl_seconds": 900}]})

    from_account_id: str
    to_account_id: str
    amount: int = Field(gt=0)
    idempotency_key: str = Field(min_length=1, max_length=160)
    description: str = ""
    # seconds until the authorisation expires; omit for the server default,
    # 0 or negative to create a hold that is already expired (used by tests)
    ttl_seconds: int | None = None


class CaptureCreate(BaseModel):
    amount: int = Field(gt=0)
    idempotency_key: str = Field(min_length=1, max_length=160)


class VoidCreate(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=160)


class TransferOut(BaseModel):
    id: str
    from_account_id: str
    to_account_id: str
    amount: int
    status: str
    description: str
    hold_id: str | None = None
    expires_at: str | None = None


class EntryOut(BaseModel):
    entry_id: str
    created_at: str
    amount: int
    direction: str
    counterparty_id: str
    transfer_id: str
    status: str
    description: str
    running_balance: int


class AuditOut(BaseModel):
    seq: int
    event_type: str
    payload: str
    prev_hash: str
    hash: str
    created_at: str


class LoginIn(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [
        {"email": "admin@ledgerline.local", "password": "the-password-from-your-env"}]})

    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class RefreshIn(BaseModel):
    refresh_token: str = Field(min_length=10, max_length=400)


class ApiKeyCreate(BaseModel):
    name: str = Field(default="", max_length=80)
    scopes: list[str] = Field(default_factory=lambda: ["read"])


class ApiKeyOut(BaseModel):
    id: str
    name: str
    prefix: str
    scopes: list[str]
    created_at: str
    last_used_at: str | None = None
