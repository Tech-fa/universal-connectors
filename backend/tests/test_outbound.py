from __future__ import annotations

import ipaddress
import socket
import ssl
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import certifi
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fakes.webhook_receiver import FakeReceiver

from app import outbound
from app.outbound import AddressError, DeliveryError, check_url, post_json
from app.settings import reset_settings_cache
from conftest import settings_environ

HOST = "hooks.example.com"
PUBLIC = "93.184.216.34"


@pytest.fixture(autouse=True)
def settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name, value in settings_environ({}).items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("ALLOW_PRIVATE_WEBHOOKS", raising=False)
    reset_settings_cache()
    yield
    monkeypatch.undo()
    reset_settings_cache()


@pytest.fixture
def allow_private(settings: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOW_PRIVATE_WEBHOOKS", "true")
    reset_settings_cache()


@pytest.fixture
def resolve(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[str]]:
    """Make every host name lead to the given addresses. Returns the names that were looked up."""

    real = socket.getaddrinfo

    def answer(*addresses: str) -> list[str]:
        asked: list[str] = []

        def getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
            if host in addresses:  # the connection itself, to an address that was checked
                return real(host, port, *args, **kwargs)
            asked.append(str(host))
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0)) for address in addresses]

        monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
        return asked

    return answer


@pytest.fixture
def receiver() -> Iterator[FakeReceiver]:
    running = FakeReceiver()
    yield running
    running.stop()


# The metadata service of cloud servers, written as an IPv6 address in three ways.
MAPPED = ["::ffff:169.254.169.254", "2002:a9fe:a9fe::", "64:ff9b::a9fe:a9fe"]
# Other metadata services, outside the link-local range.
CLOUD = ["fd00:ec2::254", "100.100.100.200", "192.0.0.192"]
PRIVATE = [
    "127.0.0.1",
    "10.0.0.5",
    "172.16.0.1",
    "192.168.1.1",
    "100.64.0.1",
    "169.254.169.254",
    "0.0.0.0",
    "224.0.0.1",
    "::1",
    "::",
    "fc00::1",
    "fe80::1",
    "fe80::1%en0",
    "fec0::1",
    "::127.0.0.1",
    "::ffff:0:127.0.0.1",
    "ff02::1",
    "::ffff:127.0.0.1",
    "2002:7f00:1::",
    *CLOUD,
    *MAPPED,
]


@pytest.mark.parametrize("address", PRIVATE)
def test_private_addresses_are_refused(resolve: Callable[..., list[str]], address: str) -> None:
    # One private address among public ones is enough.
    resolve(PUBLIC, address)
    with pytest.raises(AddressError, match="private or reserved"):
        check_url(f"https://{HOST}/x")


@pytest.mark.parametrize("host", ["127.0.0.1", "[::1]", "[::ffff:10.0.0.1]", "169.254.169.254"])
def test_a_private_address_in_the_url_is_refused(host: str) -> None:
    with pytest.raises(AddressError, match="private or reserved"):
        check_url(f"https://{host}/x")


@pytest.mark.parametrize("address", ["169.254.169.254", "fe80::1", "0.0.0.0", "224.0.0.1", *CLOUD, *MAPPED])
def test_link_local_stays_closed(allow_private: None, resolve: Callable[..., list[str]], address: str) -> None:
    resolve(address)
    with pytest.raises(AddressError, match="private or reserved"):
        check_url(f"https://{HOST}/x")


def test_http_needs_a_private_address(allow_private: None, resolve: Callable[..., list[str]]) -> None:
    resolve("10.0.0.5")
    check_url(f"http://{HOST}/x")
    resolve(PUBLIC)
    with pytest.raises(AddressError, match="must start with https"):
        check_url(f"http://{HOST}/x")


@pytest.mark.parametrize(
    "value",
    [
        "",
        "hooks.example.com/x",
        "https://",
        "https:///x",
        "ftp://hooks.example.com/x",
        "file:///etc/passwd",
        "http://hooks.example.com/x",
        "https://user:pass@hooks.example.com/x",
        "https://hooks.example.com:0/x",
        "https://hooks.example.com:99999/x",
        "https://hooks.example.com/\nx",
        "https://hooks.example.com/x#xx",
        "https://hooks.example.com/" + "x" * 2048,
    ],
)
def test_bad_urls_are_refused(resolve: Callable[..., list[str]], value: str) -> None:
    asked = resolve(PUBLIC)
    with pytest.raises(AddressError) as caught:
        check_url(value)
    assert asked == []
    shown = f"{caught.value} {caught.value.hint}"
    # The hint has an example address of its own, so only the parts that were typed in are looked for.
    assert not any(part in shown for part in ("user:pass", "passwd", "/x", "xx"))


@pytest.mark.parametrize("host", ["xn--a", "xn--ls8h.la"])
def test_a_host_that_cannot_be_decoded(resolve: Callable[..., list[str]], host: str) -> None:
    asked = resolve(PUBLIC)
    check_url(f"https://{host}/x")
    assert asked == [host]


def test_unknown_host(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise socket.gaierror("not known")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(AddressError, match="was not found"):
        check_url(f"https://{HOST}/x")


def test_calls_the_address_that_was_checked(
    allow_private: None, resolve: Callable[..., list[str]], receiver: FakeReceiver
) -> None:
    asked = resolve("127.0.0.1")
    post_json(f"http://{HOST}:{receiver.port}/x", {"text": "hello"})
    # One lookup only. A second one could answer with another address.
    assert asked == [HOST]
    assert receiver.messages == [{"text": "hello"}]
    assert receiver.hosts == [f"{HOST}:{receiver.port}"]


@pytest.mark.parametrize("status", [301, 302, 307, 400, 404, 410, 429, 500, 503])
def test_only_2xx_is_accepted(allow_private: None, receiver: FakeReceiver, status: int) -> None:
    receiver.status = status
    receiver.location = receiver.url if status < 400 else ""
    with pytest.raises(DeliveryError, match=str(status)) as caught:
        post_json(receiver.url, {"text": "hello"})
    assert receiver.calls == 1  # a redirect is not followed
    assert not caught.value.maybe_delivered
    assert "made-up-token" not in f"{caught.value} {caught.value.hint}"


def test_nobody_listens(allow_private: None, receiver: FakeReceiver) -> None:
    url = receiver.url
    receiver.stop()
    with pytest.raises(DeliveryError, match="Could not connect") as caught:
        post_json(url, {"text": "hello"})
    assert not caught.value.maybe_delivered
    assert "made-up-token" not in f"{caught.value} {caught.value.hint}"


def test_slow_receiver(allow_private: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbound, "TIMEOUT_SECONDS", 0.2)
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        with pytest.raises(DeliveryError, match="did not answer within") as caught:
            post_json(f"http://127.0.0.1:{silent.getsockname()[1]}/x", {"text": "hello"})
    assert caught.value.maybe_delivered


def test_an_answer_that_drips_in(
    allow_private: None, receiver: FakeReceiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each byte comes in time, but the whole answer does not. The job worker must not wait for it."""

    monkeypatch.setattr(outbound, "TOTAL_SECONDS", 0.5)
    receiver.drip_seconds = 0.1
    started = time.monotonic()
    with pytest.raises(DeliveryError, match="did not answer within 0.5 seconds") as caught:
        post_json(receiver.url, {"text": "hello"})
    assert time.monotonic() - started < 1.5
    assert caught.value.maybe_delivered


def test_a_broken_connection(allow_private: None, receiver: FakeReceiver) -> None:
    receiver.silent = True
    with pytest.raises(DeliveryError, match="broke") as caught:
        post_json(receiver.url, {"text": "hello"})
    assert receiver.calls == 1
    assert caught.value.maybe_delivered


def make_certificate(folder: Path, host: str) -> Path:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(host), x509.IPAddress(ipaddress.ip_address("10.9.9.9"))]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    path = folder / f"{host}.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + certificate.public_bytes(serialization.Encoding.PEM)
    )
    return path


@pytest.mark.parametrize(("name", "accepted"), [(HOST, True), ("other.example.com", False)])
def test_the_certificate_is_checked_against_the_name(
    allow_private: None,
    resolve: Callable[..., list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    name: str,
    accepted: bool,
) -> None:
    pem = make_certificate(tmp_path, name)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(pem)
    monkeypatch.setattr(certifi, "where", lambda: str(pem))
    resolve("127.0.0.1")
    receiver = FakeReceiver(tls)
    try:
        url = f"https://{HOST}:{receiver.port}/x"
        if accepted:
            post_json(url, {"text": "hello"})
        else:
            with pytest.raises(DeliveryError, match="Could not connect") as caught:
                post_json(url, {"text": "hello"})
            assert "certificate is not valid for 'hooks.example.com'" in str(caught.value.__cause__)
        assert receiver.calls == int(accepted)
    finally:
        receiver.stop()


def test_a_proxy_is_not_used(allow_private: None, receiver: FakeReceiver, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    post_json(receiver.url, {"text": "hello"})
    assert receiver.calls == 1


def test_the_second_address_is_tried(
    allow_private: None, resolve: Callable[..., list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    tried: list[str] = []

    def send(self: httpx.Client, request: httpx.Request, **_kwargs: Any) -> httpx.Response:
        tried.append(request.url.host)
        if len(tried) == 1:
            raise httpx.ConnectError("refused")
        return httpx.Response(204, request=request)

    monkeypatch.setattr(httpx.Client, "send", send)
    resolve("2606:4700::1", PUBLIC, "93.184.216.35")
    post_json(f"https://{HOST}/x", {"text": "hello"})
    assert tried == ["2606:4700::1", PUBLIC]
