from pydantic import BaseModel, EmailStr, Field

from app.services.subscriptions import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)
    timezone: str = Field(default="UTC", examples=["America/Santiago"])


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenResponse(BaseModel):
    """Field names follow OAuth2 (RFC 6749), which is what Swagger's Authorize button expects."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Seconds until the access token expires")
