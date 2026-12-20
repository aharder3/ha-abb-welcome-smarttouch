"""Tests for portal enrollment with a differently-cased username.

Only the HTTP calls are faked; keypair, CSR and digest setup are real.
"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
import types
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.x509.oid import NameOID

_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "abb_welcome"
_PKG = "abb_portal_test_pkg"


def _load_portal():
    pkg = types.ModuleType(_PKG)
    pkg.__path__ = [str(_DIR)]
    sys.modules[_PKG] = pkg
    spec = importlib.util.spec_from_file_location(
        f"{_PKG}.portal", _DIR / "portal.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


portal = _load_portal()
CERT = "-----BEGIN CERTIFICATE-----\nfake\n-----END CERTIFICATE-----"


class _Portal:
    """Fake portal that knows exactly one spelling of the username."""

    def __init__(self, account: str, reject_status: int = 401) -> None:
        self.account = account
        self.reject_status = reject_status
        self.logins: list[str] = []

    def get(self, url, params=None, **_kw):
        known = hashlib.sha256(self.account.encode()).hexdigest()
        hit = params["by_username_sha256"] == known
        return _response(200, json={"api": ["home.example"] if hit else []})

    def post(self, url, auth=None, **_kw):
        self.logins.append(auth.username)
        self.last_url = url
        if auth.username != self.account:
            return _response(self.reject_status, text="rejected")
        return _response(200, text=CERT)


def _response(status: int, text: str = "", json=None):
    resp = portal.requests.Response()
    resp.status_code = status
    resp._content = (portal._json.dumps(json) if json is not None else text).encode()
    resp.url = "https://portal.example/"
    resp.request = portal.requests.Request("GET", resp.url).prepare()
    return resp


def _install(monkeypatch, fake: _Portal) -> _Portal:
    monkeypatch.setattr(portal.requests, "get", fake.get)
    monkeypatch.setattr(portal.requests, "post", fake.post)
    return fake


def test_rejected_username_is_retried_in_lower_case(monkeypatch) -> None:
    fake = _install(monkeypatch, _Portal("max@example.com"))

    name, url, key_pem, cert_pem = portal.enroll_client("Max@Example.com", "pw", "ha")

    assert fake.logins == ["Max@Example.com", "max@example.com"]
    assert name == "max@example.com"
    # The region lookup is repeated too, as it hashes the username.
    assert url == "https://home.example"
    assert fake.last_url.startswith(url)
    assert b"PRIVATE KEY" in key_pem
    assert cert_pem.decode().strip() == CERT


def test_username_accepted_as_typed_is_kept(monkeypatch) -> None:
    fake = _install(monkeypatch, _Portal("Max@Example.com"))

    assert portal.enroll_client("Max@Example.com", "pw", "ha")[0] == "Max@Example.com"
    assert fake.logins == ["Max@Example.com"]


def test_lower_case_username_is_not_tried_twice(monkeypatch) -> None:
    fake = _install(monkeypatch, _Portal("other@example.com"))

    with pytest.raises(portal.PortalAuthError):
        portal.enroll_client("max@example.com", "pw", "ha")
    assert fake.logins == ["max@example.com"]


def test_other_portal_errors_are_not_retried(monkeypatch) -> None:
    fake = _install(monkeypatch, _Portal("max@example.com", reject_status=500))

    with pytest.raises(portal.PortalError) as err:
        portal.enroll_client("Max@Example.com", "pw", "ha")
    assert not isinstance(err.value, portal.PortalAuthError)
    assert fake.logins == ["Max@Example.com"]


def test_csr_carries_the_username_it_was_requested_for() -> None:
    _, csr_pem, _ = portal.generate_keypair_and_csr("max@example.com")
    csr = x509.load_pem_x509_csr(csr_pem)
    cn = csr.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
    assert cn == "max@example.com"
