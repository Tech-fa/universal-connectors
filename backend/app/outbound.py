"""Send JSON to an address that an admin typed in, without letting it reach the inside of the network.

The host is looked up once, every address it has is checked, and the call then goes to a checked
address. A second lookup cannot answer with another one. Redirects are not followed.
"""

from __future__ import annotations

import contextvars
import ipaddress
import json
import queue
import socket
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from app.logging import remember_secret
from app.settings import get_settings

IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

MAX_URL_LENGTH = 2048
# The job worker has one thread, so a slow receiver must not hold it for long.
TIMEOUT_SECONDS = 5.0  # to connect, and then for each part of the answer
TOTAL_SECONDS = 10.0
MAX_ADDRESSES_TRIED = 2
# IPv6 networks whose last 32 bits are an IPv4 address: NAT64, IPv4-translated and IPv4-compatible.
EMBEDDED_IPV4 = tuple(ipaddress.IPv6Network(net) for net in ("64:ff9b::/96", "::ffff:0:0:0/96", "::/96"))
# Where cloud servers hand out credentials, outside the link-local range.
METADATA = frozenset(
    ipaddress.ip_address(address) for address in ("fd00:ec2::254", "100.100.100.200", "192.0.0.192")
)


class AddressError(Exception):
    """The address may not be used. The message never holds the address."""

    def __init__(self, message: str, hint: str) -> None:
        super().__init__(message)
        self.hint = hint


class DeliveryError(Exception):
    """The receiver did not accept the call. The message never holds the address."""

    def __init__(self, message: str, hint: str, *, maybe_delivered: bool = False) -> None:
        super().__init__(message)
        self.hint = hint
        self.maybe_delivered = maybe_delivered  # the body was sent, but no answer came back


@dataclass(frozen=True)
class Target:
    """An address that was checked, and where to connect."""

    url: httpx.URL
    addresses: tuple[IpAddress, ...]


def parse_url(value: str) -> httpx.URL:
    """Read a webhook address. It may hold a token, so it is kept out of logs and errors from here on."""

    remember_secret(value)
    hint = "Send the whole address, for example https://hooks.example.com/services/abc."
    if len(value) > MAX_URL_LENGTH:
        raise AddressError(f"The address is longer than {MAX_URL_LENGTH} characters.", hint)
    try:
        url = httpx.URL(value)
        port_ok = url.port is None or 0 < url.port < 65536
    except (httpx.InvalidURL, ValueError) as exc:
        raise AddressError("The address is not a valid URL.", hint) from exc
    if url.scheme not in {"http", "https"} or not host_of(url) or not port_ok:
        raise AddressError("The address is not a valid http or https URL.", hint)
    if url.userinfo:
        raise AddressError("The address may not hold a user name or a password.", hint)
    if url.fragment:
        raise AddressError("The address may not hold a #.", hint)
    if len(url.raw_path) > 1:
        # httpx logs the address with the host replaced by an IP address, so the path is hidden on its own.
        remember_secret(url.raw_path.decode("ascii"))
    return url


def host_of(url: httpx.URL) -> str:
    """Return the host as it goes over the network. ``url.host`` fails on names such as xn--ls8h.la."""

    return url.raw_host.decode("ascii")


def check_url(value: str) -> Target:
    """Refuse an address that is not https, or that leads to a private network."""

    url = parse_url(value)
    allow_private = get_settings().ALLOW_PRIVATE_WEBHOOKS
    if url.scheme != "https" and not allow_private:
        raise AddressError("The address must start with https.", "Use the https address of the receiver.")
    addresses = _look_up(url)
    for address in addresses:
        if not _allowed(address, allow_private):
            raise AddressError(
                "The address leads to a private or reserved network.",
                "Use a public address. An operator can allow private ones with ALLOW_PRIVATE_WEBHOOKS=true.",
            )
        if url.scheme != "https" and _is_public(address):
            raise AddressError(
                "A public address must start with https.", "Use the https address of the receiver."
            )
    return Target(url=url, addresses=addresses)


def json_bytes(body: dict[str, Any]) -> bytes:
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()


def post_json(value: str, body: dict[str, Any]) -> None:
    """Send the body as ``post_bytes`` does."""

    post_bytes(value, json_bytes(body))


def post_bytes(value: str, body: bytes, headers: Mapping[str, str] | None = None) -> None:
    """Check the address and send the body, which is JSON. Any answer other than 2xx raises ``DeliveryError``.

    The timeouts of httpx start again with each byte, and a lookup has none. So the call runs in a
    thread of its own, and the caller stops waiting for it after ``TOTAL_SECONDS``.
    """

    result: queue.SimpleQueue[Exception | None] = queue.SimpleQueue()

    def run() -> None:
        try:
            _post(value, body, headers or {})
        except Exception as exc:  # noqa: BLE001 - raised again in the thread of the caller
            result.put(exc)
        else:
            result.put(None)

    # The context has the job id for the log, and the secrets that are kept out of it.
    context = contextvars.copy_context()
    threading.Thread(target=context.run, args=(run,), name="webhook", daemon=True).start()
    try:
        failure = result.get(timeout=TOTAL_SECONDS)
    except queue.Empty:
        raise _no_answer(TOTAL_SECONDS) from None
    if failure is not None:
        raise failure


def _no_answer(seconds: float) -> DeliveryError:
    return DeliveryError(
        f"The receiver did not answer within {seconds:g} seconds.",
        "Check that the receiver is up.",
        maybe_delivered=True,
    )


def _post(value: str, body: bytes, headers: Mapping[str, str]) -> None:
    target = check_url(value)
    url = target.url
    extensions: dict[str, Any] = {}
    if _as_ip(host_of(url)) is None:
        # The certificate is still checked against the name, not against the IP address.
        extensions["sni_hostname"] = host_of(url)
    failure: httpx.HTTPError | None = None
    # Settings such as HTTPS_PROXY are ignored: a proxy would look the host up again.
    with httpx.Client(timeout=TIMEOUT_SECONDS, trust_env=False, follow_redirects=False) as client:
        for address in target.addresses[:MAX_ADDRESSES_TRIED]:
            request = client.build_request(
                "POST",
                url.copy_with(host=str(address)),
                content=body,
                headers={
                    **headers,
                    "Host": url.netloc.decode("ascii"),
                    "User-Agent": "universal-connectors",
                    "Content-Type": "application/json",
                },
                extensions=extensions,
            )
            try:
                response = client.send(request, stream=True)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                failure = exc
                continue
            except httpx.TimeoutException as exc:
                raise _no_answer(TIMEOUT_SECONDS) from exc
            except httpx.HTTPError as exc:
                raise DeliveryError(
                    "The connection to the receiver broke.",
                    "Check that the receiver is up.",
                    maybe_delivered=True,
                ) from exc
            response.close()  # only the status matters, so the body is not read
            _check_status(response.status_code)
            return
    raise DeliveryError(
        "Could not connect to the receiver.", "Check that the receiver is up and that its certificate is valid."
    ) from failure


def _check_status(status: int) -> None:
    if 200 <= status < 300:
        return
    if 300 <= status < 400:
        raise DeliveryError(
            f"The receiver answered with a redirect ({status}).", "Use the address that the redirect leads to."
        )
    raise DeliveryError(
        f"The receiver answered with status {status}.",
        "Check that the address is right and that the receiver still accepts it.",
    )


def _look_up(url: httpx.URL) -> tuple[IpAddress, ...]:
    literal = _as_ip(host_of(url))
    if literal is not None:
        return (literal,)
    try:
        found = socket.getaddrinfo(host_of(url), None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise AddressError("The host of the address was not found.", "Check the spelling of the address.") from exc
    # The zone of a link-local IPv6 address, as in fe80::1%en0, is not part of the address.
    return tuple(dict.fromkeys(ipaddress.ip_address(str(row[4][0]).split("%")[0]) for row in found))


def _as_ip(host: str) -> IpAddress | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _inner(address: IpAddress) -> IpAddress:
    """Return the IPv4 address that an IPv6 address stands for, if it does."""

    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return address.ipv4_mapped
        if address.sixtofour is not None:
            return address.sixtofour
        if int(address) > 1 and any(address in network for network in EMBEDDED_IPV4):
            return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return address


def _is_public(address: IpAddress) -> bool:
    inner = _inner(address)
    site_local = isinstance(inner, ipaddress.IPv6Address) and inner.is_site_local
    return inner.is_global and not inner.is_multicast and not site_local


def _allowed(address: IpAddress, allow_private: bool) -> bool:
    if _is_public(address):
        return True
    inner = _inner(address)
    # Link-local holds the metadata service of most cloud servers, so it stays closed.
    if inner in METADATA or inner.is_link_local or inner.is_unspecified or inner.is_multicast:
        return False
    return allow_private
