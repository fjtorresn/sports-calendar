"""Sign-up and login sessions (FR-1, ADR 0006)."""

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.core.cache import Cache, get_cache
from app.core.config import get_settings
from app.core.database import get_db
from app.models import User
from app.schemas.auth import RefreshRequest, RegisterRequest, TokenResponse
from app.schemas.user import UserResponse
from app.services import auth
from app.services import subscriptions as svc
from app.services.errors import AuthenticationError

router = APIRouter()


def _token_response(pair: auth.TokenPair) -> TokenResponse:
    return TokenResponse(
        access_token=pair.access_token,
        refresh_token=pair.refresh_token,
        expires_in=get_settings().access_token_minutes * 60,
    )


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def register(body: RegisterRequest, db: Session = Depends(get_db)) -> User:
    user = svc.create_user(db, body.email, body.timezone, password=body.password)
    db.commit()
    return user


@router.post("/token", response_model=TokenResponse)
def login(
    request: Request,
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
    cache: Cache = Depends(get_cache),
) -> TokenResponse:
    """OAuth2 password flow: a form with ``username`` (your email) and ``password``.

    It's a form rather than JSON because that's what the OAuth2 spec, and therefore
    Swagger's **Authorize** button, sends.
    """
    # Behind a reverse proxy this is the proxy's address unless uvicorn trusts its headers
    # (--proxy-headers); to be configured at deployment.
    client_ip = request.client.host if request.client else "unknown"
    user = auth.authenticate(db, cache, form.username, form.password, client_ip)
    pair = auth.issue_tokens(db, user)
    db.commit()
    return _token_response(pair)


@router.post("/refresh", response_model=TokenResponse)
def refresh(body: RefreshRequest, db: Session = Depends(get_db)) -> TokenResponse:
    try:
        pair = auth.refresh(db, body.refresh_token)
    except AuthenticationError:
        # Keep a family revocation triggered by token reuse, even though the request fails.
        db.commit()
        raise
    db.commit()
    return _token_response(pair)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(body: RefreshRequest, db: Session = Depends(get_db)) -> Response:
    auth.logout(db, body.refresh_token)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
