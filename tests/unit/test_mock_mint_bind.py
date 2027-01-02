"""The mock mint must be able to bind a LAN address, not only loopback.

The QEMU Android guest reaches the host through its NAT gateway, where
127.0.0.1 is the guest itself. A mint bound only to loopback therefore cannot
serve the buyer: the exit advert (http://<lan-ip>:3338) would name a mint the
guest can never reach. MOCK_MINT_BIND lets the lane bind the host LAN address.
"""
from __future__ import annotations

import importlib
import socket


def _reload(monkeypatch, value: str | None):
    import lib.mock_mint as mock_mint

    if value is None:
        monkeypatch.delenv("MOCK_MINT_BIND", raising=False)
    else:
        monkeypatch.setenv("MOCK_MINT_BIND", value)
    importlib.reload(mock_mint)
    return mock_mint


def test_mock_mint_bind_override_is_honoured(monkeypatch):
    mock_mint = _reload(monkeypatch, "0.0.0.0")
    try:
        assert mock_mint._BIND_ADDRESS == "0.0.0.0"
    finally:
        _reload(monkeypatch, None)


def test_mock_mint_default_stays_loopback(monkeypatch):
    mock_mint = _reload(monkeypatch, None)
    try:
        assert mock_mint._BIND_ADDRESS in ("127.0.0.1", "::")
    finally:
        _reload(monkeypatch, None)


def test_mock_mint_bind_override_is_actually_bindable(monkeypatch):
    mock_mint = _reload(monkeypatch, "0.0.0.0")
    try:
        server = mock_mint.ThreadingHTTPServer(("0.0.0.0", 0), mock_mint.MintHandler)
        try:
            assert server.server_address[0] == "0.0.0.0"
        finally:
            server.server_close()
    finally:
        _reload(monkeypatch, None)


def test_mock_mint_rejects_no_loopback_only_address(monkeypatch):
    """A LAN override must not silently fall back to loopback."""
    mock_mint = _reload(monkeypatch, "192.0.2.1")
    try:
        # 192.0.2.1 is TEST-NET-1: not a local interface, bind must fail loudly
        # rather than resetting the address to 127.0.0.1 behind the caller.
        assert mock_mint._BIND_ADDRESS == "192.0.2.1"
        try:
            mock_mint.ThreadingHTTPServer(("192.0.2.1", 0), mock_mint.MintHandler)
        except OSError:
            pass
        else:  # pragma: no cover - the environment would have to own TEST-NET-1
            raise AssertionError("expected an OSError for an unowned address")
    finally:
        _reload(monkeypatch, None)


def test_socket_family_follows_the_override(monkeypatch):
    mock_mint = _reload(monkeypatch, "::")
    try:
        assert mock_mint.ThreadingHTTPServer.address_family == socket.AF_INET6
    finally:
        _reload(monkeypatch, None)
    mock_mint = _reload(monkeypatch, "0.0.0.0")
    try:
        assert mock_mint.ThreadingHTTPServer.address_family == socket.AF_INET
    finally:
        _reload(monkeypatch, None)
