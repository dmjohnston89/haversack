"""Cloudflare Access JWT verification and owner/viewer roles."""

import urllib.error
from dataclasses import dataclass
from typing import Literal

import jwt
from fastapi import HTTPException, Request

from haversack.config import AccessConfig

JWT_HEADER = "Cf-Access-Jwt-Assertion"
_LEEWAY_SECONDS = 30
_NO_KEY_MARKER = "Unable to find a signing key"


class AuthError(Exception):
    """The token is missing, malformed or not acceptable."""


class AuthUnavailable(Exception):
    """The signing keys could not be fetched; fail closed."""


@dataclass(frozen=True)
class Identity:
    email: str | None
    role: Literal["owner", "viewer"]


class AccessVerifier:
    def __init__(self, access: AccessConfig, jwks_client: jwt.PyJWKClient | None = None) -> None:
        self._access = access
        self._jwks = jwks_client or jwt.PyJWKClient(access.certs_url, lifespan=3600, timeout=5)

    def verify(self, token: str) -> str:
        """Return the lowercased email of a valid Access token, else raise AuthError or AuthUnavailable."""
        try:
            key = self._jwks.get_signing_key_from_jwt(token).key
        except (jwt.PyJWKClientConnectionError, jwt.PyJWKSetError):
            raise AuthUnavailable("could not fetch signing keys") from None
        except jwt.PyJWKClientError as exc:
            if _NO_KEY_MARKER in str(exc):
                raise AuthError("unknown signing key") from None
            raise AuthUnavailable("could not fetch signing keys") from None
        except jwt.PyJWTError:
            raise AuthError("malformed token") from None
        except (urllib.error.URLError, OSError):
            raise AuthUnavailable("could not fetch signing keys") from None
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=self._access.audience,
                issuer=self._access.issuer,
                leeway=_LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "aud", "iss", "email"]},
            )
        except jwt.PyJWTError:
            raise AuthError("invalid token") from None
        email = claims["email"]
        if not isinstance(email, str) or not email.strip():
            raise AuthError("invalid email claim")
        return email.strip().lower()


def current_identity(request: Request) -> Identity:
    state = request.app.state
    if state.mode == "lan":
        return Identity(None, "owner")
    token = request.headers.get(JWT_HEADER)
    if not token:
        raise HTTPException(401, "Cloudflare Access login required")
    try:
        email = state.verifier.verify(token)
    except AuthError:
        raise HTTPException(401, "Cloudflare Access login required") from None
    except AuthUnavailable:
        raise HTTPException(503, "Authentication temporarily unavailable") from None
    role = "owner" if email in state.config.owner_emails else "viewer"
    return Identity(email, role)


def require_owner(request: Request) -> Identity:
    identity = current_identity(request)
    if identity.role != "owner":
        raise HTTPException(403, "Owner access required")
    return identity
