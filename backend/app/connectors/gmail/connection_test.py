"""Gmail connection test: profile, granted scopes, one account, and optional Pub/Sub."""

from __future__ import annotations

import base64
import json
import threading
import time
from typing import Any

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from app.kit import http, oauth, vault
from app.kit.errors import ApiError
from app.kit.vault import VaultError

from .client import GmailClient
from .errors import RECONNECT_HINT

CONNECTED_EMAIL = "connected_email"
GMAIL_PUSH_ACCOUNT = "gmail-api-push@system.gserviceaccount.com"
PUBSUB_SCOPE = "https://www.googleapis.com/auth/pubsub"
PUBLISH_ROLES = {
    "roles/pubsub.publisher",
    "roles/pubsub.admin",
    "roles/owner",
    "roles/editor",
}
_TOKEN_SKEW_SECONDS = 60.0
_token_cache: dict[str, tuple[str, float]] = {}
_token_lock = threading.Lock()


def requested_scopes(settings: dict[str, Any]) -> tuple[str, ...]:
    access = settings.get("access") or "read_only"
    if access == "read_write":
        return ("gmail.modify", "gmail.send")
    return ("gmail.readonly",)


def _scope_names(raw: str) -> set[str]:
    names: set[str] = set()
    for item in raw.split():
        names.add(item.rsplit("/", 1)[-1])
    return names


def _problem(field: str, message: str, hint: str) -> dict[str, Any]:
    return {"ok": False, "problems": [{"field": field, "message": message, "hint": hint}]}


def _warning(field: str, message: str, hint: str) -> dict[str, str]:
    return {"field": field, "message": message, "hint": hint}


def test_connection(config: dict[str, Any]) -> dict[str, Any]:
    from app.connectors.gmail import TOKENINFO_URL

    try:
        token = oauth.access_token()
    except Exception:  # noqa: BLE001 - a missing token is a failed test
        return _problem(
            "client_id",
            "The Gmail account is not connected.",
            "Connect the Google account, then run the test again.",
        )

    info = http.get(TOKENINFO_URL, params={"access_token": token})
    if info.status_code >= 400:
        return _problem(
            "client_id",
            "Google refused the access token.",
            "Connect the account again.",
        )
    payload = info.json() if info.headers.get("content-type", "").startswith("application/json") else {}
    granted = _scope_names(str(payload.get("scope") or ""))
    missing = [scope for scope in requested_scopes(config) if scope not in granted]
    if missing:
        named = ", ".join(missing)
        return _problem(
            "access",
            f"Google did not grant the required scope {named}.",
            "Connect again and leave every requested permission ticked.",
        )

    try:
        profile = GmailClient(interactive=True).get_profile()
    except ApiError as exc:
        if exc.code == "integration_disconnected":
            return _problem("client_id", exc.message, exc.hint or RECONNECT_HINT)
        if exc.code == "provider_scope_missing":
            missing_scope = ""
            if isinstance(exc.details, dict):
                missing_scope = str(exc.details.get("missing_scope") or "")
            named = missing_scope or ", ".join(requested_scopes(config))
            return _problem(
                "access",
                f"Google did not grant the required scope {named}.",
                f"Connect again and grant {named}.",
            )
        return _problem(
            "client_id",
            "Gmail refused the profile request.",
            "Connect the account again.",
        )
    except Exception:  # noqa: BLE001 - a provider failure is a failed test
        return _problem(
            "client_id",
            "Gmail refused the profile request.",
            "Connect the account again.",
        )

    email = profile.get("emailAddress") if isinstance(profile, dict) else None
    if not isinstance(email, str) or not email:
        return _problem(
            "client_id",
            "Gmail did not return the connected address.",
            "Connect the account again.",
        )
    raw_count = profile.get("messagesTotal")
    messages_total = raw_count if isinstance(raw_count, int) else 0

    try:
        stored = vault.get(CONNECTED_EMAIL)
    except VaultError:
        stored = None
    if isinstance(stored, str) and stored and stored != email:
        return _problem(
            "client_id",
            f"This integration is already connected to {stored}, not {email}.",
            f"Reconnect {stored}, or create a new integration for {email}.",
        )

    vault.set(CONNECTED_EMAIL, email)
    result: dict[str, Any] = {"ok": True, "email": email, "messages_total": messages_total}
    warnings = _pubsub_warnings(config)
    if warnings:
        result["warnings"] = warnings
    return result


def pubsub_in_use(config: dict[str, Any]) -> bool:
    return any(
        str(config.get(field) or "").strip()
        for field in (
            "pubsub_project_id",
            "pubsub_topic",
            "pubsub_subscription",
            "pubsub_service_account",
        )
    )


def _pubsub_warnings(config: dict[str, Any]) -> list[dict[str, str]]:
    if not pubsub_in_use(config):
        return []

    warnings: list[dict[str, str]] = []
    topic = _topic_name(config)
    subscription = _subscription_name(config)
    if not topic:
        warnings.append(
            _warning(
                "pubsub_topic",
                "The Pub/Sub topic is missing.",
                "Set the topic to projects/<project>/topics/<topic>. Until then this integration polls.",
            )
        )
    if not subscription:
        warnings.append(
            _warning(
                "pubsub_subscription",
                "The Pub/Sub subscription is missing.",
                "Set the pull subscription name. Until then this integration polls.",
            )
        )

    token = _pubsub_token(config)
    if token is None:
        warnings.append(
            _warning(
                "pubsub_service_account",
                "Pub/Sub is filled in, but the service-account JSON is missing or not usable.",
                "Upload a service-account JSON key that can read the topic and subscription. Until then this integration polls.",
            )
        )
        return warnings

    if topic:
        topic_response = _pubsub_get(topic, token)
        if topic_response is None or topic_response.status_code == 404:
            warnings.append(
                _warning(
                    "pubsub_topic",
                    "The Pub/Sub topic does not exist.",
                    "Create the topic in Google Cloud Console under Pub/Sub → Topics. Until then this integration polls.",
                )
            )
        elif topic_response.status_code >= 400:
            warnings.append(
                _warning(
                    "pubsub_topic",
                    "The Pub/Sub topic could not be read.",
                    "Give the service account permission to view the topic. Until then this integration polls.",
                )
            )
        else:
            policy = _pubsub_get(f"{topic}:getIamPolicy", token)
            if policy is None or policy.status_code >= 400 or not _gmail_may_publish(policy):
                warnings.append(
                    _warning(
                        "pubsub_topic",
                        "Gmail cannot publish to the Pub/Sub topic.",
                        f"Grant Pub/Sub Publisher on the topic to {GMAIL_PUSH_ACCOUNT}. Until then this integration polls.",
                    )
                )

    if subscription:
        sub_response = _pubsub_get(subscription, token)
        if sub_response is None or sub_response.status_code == 404:
            warnings.append(
                _warning(
                    "pubsub_subscription",
                    "The Pub/Sub subscription does not exist.",
                    "Create a pull subscription on the topic. Until then this integration polls.",
                )
            )
        elif sub_response.status_code >= 400:
            warnings.append(
                _warning(
                    "pubsub_subscription",
                    "The Pub/Sub subscription could not be read.",
                    "Give the service account permission to view the subscription. Until then this integration polls.",
                )
            )
        elif topic:
            body = _json(sub_response)
            linked = str(body.get("topic") or "")
            if linked and linked != topic:
                warnings.append(
                    _warning(
                        "pubsub_subscription",
                        "The Pub/Sub subscription is not on the named topic.",
                        "Use a pull subscription on the topic named in the form. Until then this integration polls.",
                    )
                )
    return warnings


def _topic_name(config: dict[str, Any]) -> str:
    topic = str(config.get("pubsub_topic") or "").strip()
    if topic:
        return topic
    return ""


def _subscription_name(config: dict[str, Any]) -> str:
    raw = str(config.get("pubsub_subscription") or "").strip()
    if not raw:
        return ""
    if raw.startswith("projects/"):
        return raw
    project = str(config.get("pubsub_project_id") or "").strip()
    if not project:
        topic = _topic_name(config)
        parts = topic.split("/")
        if len(parts) >= 2 and parts[0] == "projects":
            project = parts[1]
    if not project:
        return ""
    return f"projects/{project}/subscriptions/{raw}"


def _pubsub_token(config: dict[str, Any]) -> str | None:
    raw = config.get("pubsub_service_account")
    info = _service_account_info(raw)
    if info is None:
        return None
    from app.connectors.gmail import TOKEN_URL

    cache_key = f"{info['client_email']}|{TOKEN_URL}"
    now = time.time()
    with _token_lock:
        cached = _token_cache.get(cache_key)
        if cached is not None and cached[1] > now:
            return cached[0]
    try:
        assertion = _service_account_jwt(info)
    except Exception:  # noqa: BLE001 - a bad key is a warning, not a crash
        return None

    try:
        response = httpx.post(
            TOKEN_URL,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
            timeout=30.0,
        )
    except httpx.HTTPError:
        return None
    if response.status_code >= 400:
        return None
    payload = _json(response)
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        return None
    expires_in = payload.get("expires_in")
    try:
        lifetime = float(expires_in) if expires_in is not None else 3600.0
    except (TypeError, ValueError):
        lifetime = 3600.0
    with _token_lock:
        _token_cache[cache_key] = (token, now + max(lifetime - _TOKEN_SKEW_SECONDS, 1.0))
    return token


def _service_account_info(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        info = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(parsed, dict):
            return None
        info = parsed
    else:
        return None
    if not isinstance(info.get("client_email"), str) or not isinstance(info.get("private_key"), str):
        return None
    return info


def _service_account_jwt(info: dict[str, Any]) -> str:
    from app.connectors.gmail import TOKEN_URL

    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    if isinstance(info.get("private_key_id"), str) and info["private_key_id"]:
        header["kid"] = info["private_key_id"]
    claims = {
        "iss": info["client_email"],
        "scope": PUBSUB_SCOPE,
        "aud": TOKEN_URL,
        "iat": now,
        "exp": now + 3600,
    }
    signing_input = f"{_b64(header)}.{_b64(claims)}".encode("ascii")
    key = serialization.load_pem_private_key(info["private_key"].encode("utf-8"), password=None)
    if not isinstance(key, RSAPrivateKey):
        raise TypeError("The Pub/Sub service-account key must be RSA.")
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input.decode('ascii')}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode('ascii')}"


def _b64(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _pubsub_get(resource: str, token: str) -> httpx.Response | None:
    from app.connectors.gmail import PUBSUB_API_BASE

    url = f"{PUBSUB_API_BASE.rstrip('/')}/v1/{resource}"
    try:
        return httpx.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=30.0)
    except httpx.HTTPError:
        return None


def _gmail_may_publish(response: httpx.Response) -> bool:
    policy = _json(response)
    bindings = policy.get("bindings")
    if not isinstance(bindings, list):
        return False
    wanted = {
        f"serviceAccount:{GMAIL_PUSH_ACCOUNT}",
        GMAIL_PUSH_ACCOUNT,
    }
    for binding in bindings:
        if not isinstance(binding, dict):
            continue
        role = str(binding.get("role") or "")
        members = binding.get("members")
        if role not in PUBLISH_ROLES or not isinstance(members, list):
            continue
        if any(member in wanted for member in members):
            return True
    return False


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}
