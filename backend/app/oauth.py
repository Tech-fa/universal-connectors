"""OAuth 2.0 connect, callback, encrypted tokens, and refresh."""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode, urlparse, urlunparse

from sqlalchemy import DateTime, ForeignKey, String, Text, Uuid, select
from sqlalchemy.orm import Mapped, mapped_column

from app.connectors.base import OAuthConfig
from app.connectors.registry import LoadedConnector, get_enabled
from app.db import Base, get_session_factory
from app.errors import ApiError
from app.integrations.models import Integration
from app.integrations.status import set_status
from app.kit import http as kit_http
from app.logging import remember_secret, set_integration_id
from app.settings import get_settings
from app.vault import VaultError, decrypt_integration_settings, decrypt_secret, encrypt_secret

STATE_TTL = timedelta(minutes=10)
CONNECTED_PAGE = (
    "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
    "<title>Connected</title></head><body><p>Connected</p></body></html>"
)
CONNECT_FAILED_PAGE = (
    "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
    "<title>Could not connect</title></head><body><p>Could not connect</p></body></html>"
)
REFRESH_SKEW = timedelta(minutes=5)
ACCESS_TOKEN_NAME = "oauth_access_token"
REFRESH_TOKEN_NAME = "oauth_refresh_token"
EXPIRES_AT_NAME = "oauth_expires_at"
REFRESH_ATTEMPTS = 3


class OAuthState(Base):
    __tablename__ = "oauth_states"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    nonce: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    integration_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("integrations.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    code_verifier: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


def redirect_url() -> str:
    """Address the provider sends the browser back to."""

    return get_settings().PUBLIC_URL.rstrip("/") + "/api/oauth/callback"


def _requested_scopes(
    connector: LoadedConnector,
    config: OAuthConfig,
    settings: dict[str, Any],
) -> tuple[str, ...]:
    """Use a connector chooser when the form decides the scopes."""

    module = importlib.import_module(connector.module)
    chooser = getattr(module, "oauth_scopes", None)
    if callable(chooser):
        chosen = chooser(settings)
        if isinstance(chosen, (list, tuple)):
            return tuple(str(item) for item in chosen if str(item))
    return config.scopes


def oauth_config(connector: LoadedConnector) -> OAuthConfig:
    declared = connector.oauth
    if isinstance(declared, OAuthConfig):
        return declared
    raise ApiError(
        "invalid_request",
        "This connector does not declare OAuth addresses.",
        hint="Save an integration for a connector that uses OAuth.",
    )


def start_connect(integration_id: uuid.UUID, user_id: uuid.UUID) -> dict[str, str | None]:
    """Create a one-time state and return the provider consent URL."""

    from app.auth.service import hold_user
    from app.integrations.store import get_integration

    integration = get_integration(integration_id)
    set_integration_id(str(integration.id))
    if integration.status in {"draft", "paused"}:
        raise ApiError("integration_not_ready" if integration.status == "draft" else "integration_paused")
    connector = get_enabled(integration.connector_slug)
    if connector is None:
        raise ApiError("connector_not_found")
    if not connector.oauth:
        return {"authorization_url": None, "redirect_url": None}
    config = oauth_config(connector)
    settings = decrypt_integration_settings(
        integration.id, integration.settings, integration.connector_slug
    )
    client_id = settings.get(config.client_id_field)
    if not isinstance(client_id, str) or not client_id:
        raise ApiError(
            "invalid_request",
            "The OAuth client id is missing.",
            hint="Save the client id on the integration form, then connect again.",
        )

    nonce = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64) if config.pkce else None
    now = datetime.now(timezone.utc)
    with get_session_factory().begin() as session:
        hold_user(session, user_id)
        session.add(
            OAuthState(
                id=uuid.uuid4(),
                nonce=nonce,
                integration_id=integration.id,
                user_id=user_id,
                code_verifier=verifier,
                expires_at=now + STATE_TTL,
                used_at=None,
                created_at=now,
            )
        )

    if integration.status in {"disconnected", "error"}:
        set_status(
            integration.id,
            "connecting",
            reason="Waiting for the user to connect the account.",
            fix_hint="Complete the provider consent.",
        )

    params: dict[str, str] = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_url(),
        "state": _sign_state(nonce),
    }
    scopes = _requested_scopes(connector, config, settings)
    if scopes:
        params["scope"] = " ".join(scopes)
    params.update(config.extra_params)
    if verifier is not None:
        params["code_challenge"] = _pkce_challenge(verifier)
        params["code_challenge_method"] = "S256"
    url = _with_query(config.authorize_url, params)
    return {"authorization_url": url, "redirect_url": redirect_url()}


def finish_callback(
    *,
    user_id: uuid.UUID | None,
    state: str | None,
    code: str | None,
    error: str | None,
) -> str:
    """Validate the callback, store tokens, test the connection, return a result page."""

    if not state:
        raise _bad_state()
    nonce = _nonce_from_state(state)
    now = datetime.now(timezone.utc)
    with get_session_factory().begin() as session:
        row = session.scalar(select(OAuthState).where(OAuthState.nonce == nonce).with_for_update())
        if row is None:
            raise _bad_state()
        if user_id is not None and row.user_id != user_id:
            raise _bad_state()
        if row.used_at is not None:
            raise _bad_state()
        expires_at = row.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= now:
            raise _bad_state()
        row.used_at = now
        integration_id = row.integration_id
        verifier = row.code_verifier
        session.flush()

    from app.integrations.store import _test_and_store, get_integration

    set_integration_id(str(integration_id))
    if error or not code:
        return CONNECT_FAILED_PAGE

    previous_tokens: dict[str, str | None] | None = None
    stored_new_tokens = False
    try:
        integration = get_integration(integration_id)
        if integration.status == "paused":
            return CONNECT_FAILED_PAGE
        connector = get_enabled(integration.connector_slug)
        if connector is None:
            raise ApiError("connector_not_found")
        oauth_config(connector)
        previous_tokens = _snapshot_tokens(integration.id)
        tokens = exchange_code(
            connector.slug,
            code,
            code_verifier=verifier,
            integration_id=integration.id,
        )
        _store_tokens(integration.id, tokens)
        stored_new_tokens = True
        tested = get_integration(integration.id)
        result = _test_and_store(tested)
        if result.get("ok") is True:
            set_status(
                integration.id,
                "active",
                reason="The account is connected.",
                fix_hint="Use the integration.",
            )
            return CONNECTED_PAGE
        if previous_tokens.get(ACCESS_TOKEN_NAME):
            _restore_tokens(integration.id, previous_tokens)
        reason, hint = _failed_test_reason(result)
        set_status(
            integration.id,
            "error",
            reason=reason,
            fix_hint=hint,
        )
        return CONNECT_FAILED_PAGE
    except ApiError:
        if stored_new_tokens and previous_tokens and previous_tokens.get(ACCESS_TOKEN_NAME):
            _restore_tokens(integration_id, previous_tokens)
        return CONNECT_FAILED_PAGE


def authorization_url(connector: str, **kwargs: Any) -> str:
    integration_id = kwargs.get("integration_id")
    user_id = kwargs.get("user_id")
    if integration_id is None or user_id is None:
        raise ApiError(
            "invalid_request",
            "A connect URL needs an integration and a user.",
            hint="Call POST /api/integrations/{id}/connect.",
        )
    loaded = get_enabled(connector)
    if loaded is None:
        raise ApiError("connector_not_found")
    url = start_connect(uuid.UUID(str(integration_id)), uuid.UUID(str(user_id)))["authorization_url"]
    if not url:
        raise ApiError(
            "invalid_request",
            "This connector does not use OAuth.",
            hint="Save the form; this connector does not need a provider sign-in.",
        )
    return url


def exchange_code(connector: str, code: str, **kwargs: Any) -> dict[str, Any]:
    loaded = get_enabled(connector)
    if loaded is None:
        raise ApiError("connector_not_found")
    config = oauth_config(loaded)
    integration_id = kwargs.get("integration_id")
    settings = _client_settings(loaded, integration_id)
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_url(),
        "client_id": settings["client_id"],
        "client_secret": settings["client_secret"],
    }
    verifier = kwargs.get("code_verifier")
    if isinstance(verifier, str) and verifier:
        data["code_verifier"] = verifier
    return _token_request(config.token_url, data)


def refresh_token(connector: str, refresh_token_value: str, **kwargs: Any) -> dict[str, Any]:
    loaded = get_enabled(connector)
    if loaded is None:
        raise ApiError("connector_not_found")
    config = oauth_config(loaded)
    settings = _client_settings(loaded, kwargs.get("integration_id"))
    data = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token_value,
        "client_id": settings["client_id"],
        "client_secret": settings["client_secret"],
    }
    return _token_request(config.token_url, data, refreshing=True)


def access_token(integration_id: uuid.UUID | None = None, *, force_refresh: bool = False) -> str:
    """Return a usable access token, refreshing it when it is close to expiry."""

    resolved = integration_id if integration_id is not None else _bound_integration_id()
    set_integration_id(str(resolved))
    seen_ciphertext = _access_ciphertext(resolved) if force_refresh else None
    if force_refresh or _needs_refresh(resolved):
        _refresh_locked(resolved, force=force_refresh, seen_ciphertext=seen_ciphertext)
    try:
        token = decrypt_secret(resolved, ACCESS_TOKEN_NAME)
    except VaultError as exc:
        raise ApiError(
            "integration_not_ready",
            "This integration has no access token.",
            hint="Connect the account, then try again.",
        ) from exc
    if not isinstance(token, str) or not token:
        raise ApiError("integration_not_ready")
    remember_secret(token)
    return token


def revoke_tokens(integration_id: uuid.UUID) -> None:
    """Revoke the stored OAuth token at the provider. Missing tokens are skipped."""

    from app.integrations.store import get_integration

    integration = get_integration(integration_id)
    connector = get_enabled(integration.connector_slug)
    if connector is None or not connector.oauth:
        return
    config = oauth_config(connector)
    if not config.revoke_url:
        return
    token = _token_to_revoke(integration_id)
    if token is None:
        return
    remember_secret(token)
    settings = _client_settings(connector, integration_id)
    data = {
        "token": token,
        "client_id": settings["client_id"],
        "client_secret": settings["client_secret"],
    }
    response = kit_http.post(config.revoke_url, data=data, headers={"Accept": "application/json"})
    if response.status_code >= 400:
        raise RuntimeError("provider refused the revoke request")


def _token_to_revoke(integration_id: uuid.UUID) -> str | None:
    for name in (REFRESH_TOKEN_NAME, ACCESS_TOKEN_NAME):
        try:
            value = decrypt_secret(integration_id, name)
        except VaultError:
            continue
        if isinstance(value, str) and value:
            return value
    return None


def ensure_fresh_token(integration_id: uuid.UUID) -> None:
    """Refresh the access token when a connector call is about to use it."""

    from app.integrations.store import get_integration

    integration = get_integration(integration_id)
    connector = get_enabled(integration.connector_slug)
    if connector is None or not connector.oauth:
        return
    if integration.status in {"draft", "connecting", "paused", "disconnected"}:
        return
    access_token(integration_id)


def _refresh_locked(
    integration_id: uuid.UUID,
    *,
    force: bool,
    seen_ciphertext: bytes | None = None,
) -> None:
    last_error: Exception | None = None
    for _attempt in range(REFRESH_ATTEMPTS):
        try:
            _refresh_once(integration_id, force=force, seen_ciphertext=seen_ciphertext)
            return
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001 - temporary provider errors are retried
            last_error = exc
    raise ApiError(
        "service_unavailable",
        "The provider could not refresh the access token.",
        hint="Try again later.",
    ) from last_error


def _refresh_once(
    integration_id: uuid.UUID,
    *,
    force: bool,
    seen_ciphertext: bytes | None = None,
) -> None:
    session = get_session_factory()()
    try:
        integration = session.get(Integration, integration_id, with_for_update=True)
        if integration is None:
            raise ApiError("integration_not_found")
        if force:
            current = _access_ciphertext(integration_id)
            if seen_ciphertext is not None and current != seen_ciphertext:
                session.commit()
                return
        elif not _needs_refresh(integration_id):
            session.commit()
            return
        try:
            refresh_value = decrypt_secret(integration_id, REFRESH_TOKEN_NAME)
        except VaultError as exc:
            session.commit()
            _mark_disconnected(integration_id)
            raise ApiError("integration_disconnected") from exc
        if not isinstance(refresh_value, str) or not refresh_value:
            session.commit()
            _mark_disconnected(integration_id)
            raise ApiError("integration_disconnected")
        remember_secret(refresh_value)
        try:
            tokens = refresh_token(
                integration.connector_slug,
                refresh_value,
                integration_id=integration_id,
            )
        except _InvalidGrant:
            session.commit()
            _mark_disconnected(integration_id)
            raise ApiError("integration_disconnected") from None
        _store_tokens(integration_id, tokens, previous_refresh=refresh_value)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _access_ciphertext(integration_id: uuid.UUID) -> bytes | None:
    from app.vault import IntegrationSecret

    with get_session_factory()() as session:
        row = session.get(IntegrationSecret, (integration_id, ACCESS_TOKEN_NAME))
        if row is None:
            return None
        return bytes(row.ciphertext)


def _needs_refresh(integration_id: uuid.UUID) -> bool:
    try:
        raw = decrypt_secret(integration_id, EXPIRES_AT_NAME)
    except VaultError:
        return False
    if not isinstance(raw, str) or not raw:
        return False
    try:
        expires_at = datetime.fromisoformat(raw)
    except ValueError:
        return True
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= datetime.now(timezone.utc) + REFRESH_SKEW


def _snapshot_tokens(integration_id: uuid.UUID) -> dict[str, str | None]:
    """Copy the tokens already stored for this integration, if any."""

    snapshot: dict[str, str | None] = {}
    for name in (ACCESS_TOKEN_NAME, REFRESH_TOKEN_NAME, EXPIRES_AT_NAME):
        try:
            value = decrypt_secret(integration_id, name)
        except VaultError:
            snapshot[name] = None
            continue
        snapshot[name] = value if isinstance(value, str) and value else None
    return snapshot


def _restore_tokens(integration_id: uuid.UUID, snapshot: dict[str, str | None]) -> None:
    """Put back the tokens that were stored before a failed reconnect."""

    for name, value in snapshot.items():
        if isinstance(value, str) and value:
            encrypt_secret(integration_id, name, value)
            remember_secret(value)


def _failed_test_reason(result: dict[str, Any]) -> tuple[str, str]:
    reason = "The connection test failed."
    hint = "Correct the saved settings and connect again."
    problems = result.get("problems") if isinstance(result, dict) else None
    if isinstance(problems, list) and problems and isinstance(problems[0], dict):
        message = problems[0].get("message")
        problem_hint = problems[0].get("hint")
        if isinstance(message, str) and message:
            reason = message
        if isinstance(problem_hint, str) and problem_hint:
            hint = problem_hint
    return reason, hint


def _store_tokens(
    integration_id: uuid.UUID,
    tokens: dict[str, Any],
    *,
    previous_refresh: str | None = None,
) -> None:
    access = tokens.get("access_token")
    if not isinstance(access, str) or not access:
        raise ApiError(
            "invalid_request",
            "The provider did not return an access token.",
            hint="Connect the account again.",
        )
    remember_secret(access)
    encrypt_secret(integration_id, ACCESS_TOKEN_NAME, access)
    refresh = tokens.get("refresh_token")
    if isinstance(refresh, str) and refresh:
        remember_secret(refresh)
        encrypt_secret(integration_id, REFRESH_TOKEN_NAME, refresh)
    elif previous_refresh:
        encrypt_secret(integration_id, REFRESH_TOKEN_NAME, previous_refresh)
    expires_in = tokens.get("expires_in")
    if isinstance(expires_in, (int, float)) and expires_in > 0:
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))
        encrypt_secret(integration_id, EXPIRES_AT_NAME, expires_at.isoformat())
    elif isinstance(tokens.get("expires_at"), str):
        encrypt_secret(integration_id, EXPIRES_AT_NAME, tokens["expires_at"])


class _InvalidGrant(Exception):
    """The provider rejected the refresh token."""


def _token_request(url: str, data: dict[str, str], *, refreshing: bool = False) -> dict[str, Any]:
    response = kit_http.post(url, data=data, headers={"Accept": "application/json"})
    payload: dict[str, Any]
    try:
        parsed = response.json()
        payload = parsed if isinstance(parsed, dict) else {}
    except ValueError:
        payload = {}
    error = payload.get("error")
    if refreshing and error == "invalid_grant":
        raise _InvalidGrant()
    if response.status_code >= 500 or response.status_code == 429:
        raise RuntimeError("temporary provider error")
    if response.status_code >= 400 or error:
        raise ApiError(
            "invalid_request",
            "The provider refused the token request.",
            hint="Connect the account again.",
        )
    return payload


def _client_settings(connector: LoadedConnector, integration_id: Any) -> dict[str, str]:
    if integration_id is None:
        integration_id = _bound_integration_id()
    from app.integrations.store import get_integration

    integration = get_integration(uuid.UUID(str(integration_id)))
    config = oauth_config(connector)
    settings = decrypt_integration_settings(
        integration.id, integration.settings, integration.connector_slug
    )
    client_id = settings.get(config.client_id_field)
    client_secret = settings.get(config.client_secret_field)
    if not isinstance(client_id, str) or not isinstance(client_secret, str):
        raise ApiError(
            "invalid_request",
            "The OAuth client credentials are missing.",
            hint="Save the client id and client secret, then connect again.",
        )
    remember_secret(client_secret)
    return {"client_id": client_id, "client_secret": client_secret}


def _bound_integration_id() -> uuid.UUID:
    from app.kit.context import get_vault_integration

    return get_vault_integration()


def _mark_disconnected(integration_id: uuid.UUID) -> None:
    from app.integrations.store import get_integration

    integration = get_integration(integration_id)
    if integration.status == "disconnected":
        return
    if integration.status in {"active", "error", "connecting"}:
        set_status(
            integration_id,
            "disconnected",
            reason="The provider rejected the refresh token.",
            fix_hint="Reconnect the account.",
        )


def _sign_state(nonce: str) -> str:
    return f"{nonce}.{_state_mac(nonce)}"


def _nonce_from_state(state: str) -> str:
    nonce, separator, mac = state.partition(".")
    if not separator or not nonce or not mac:
        raise _bad_state()
    if not hmac.compare_digest(mac, _state_mac(nonce)):
        raise _bad_state()
    return nonce


def _state_mac(nonce: str) -> str:
    key = get_settings().MASTER_KEYS[0]
    return hmac.new(key, nonce.encode("utf-8"), hashlib.sha256).hexdigest()


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _with_query(url: str, params: dict[str, str]) -> str:
    parsed = urlparse(url)
    extra = urlencode(params)
    query = f"{parsed.query}&{extra}" if parsed.query else extra
    return urlunparse(parsed._replace(query=query))


def _bad_state() -> ApiError:
    return ApiError(
        "invalid_request",
        "The OAuth state is not valid.",
        hint="Start the connection again from the integration.",
    )
