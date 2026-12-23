"""Secrets: only the SECRET_TOOLS return them, in full; no other tool, filter or log line carries them."""
import json
import logging

import httpx
import pytest

from rootly_mcp import api_client, server
from rootly_mcp.api_client import RootlyCredentials
from rootly_mcp.server import create_mcp_server
from rootly_mcp.tools import generated as G
from rootly_mcp.tools.generated_ops import OPS

BY = {o["name"]: o for o in OPS}
LONG = "tok_" + "A1b2C3d4" * 200  # longer than the per-string cap


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    token = server._credentials_var.set(RootlyCredentials(api_token="tok"))
    yield
    server._credentials_var.reset(token)
    monkeypatch.setattr(api_client, "_shared_http_client", None)


def _serve(monkeypatch, payload, status=200):
    monkeypatch.setattr(api_client, "_shared_http_client",
                        httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=payload))))


_MCP = []


async def _text(name, args):
    if not _MCP:
        _MCP.append(create_mcp_server(check_grant=lambda n: True))
    out = await _MCP[0].call_tool(name, args)
    content = out[0] if isinstance(out, tuple) else out
    return content[0].text


def _args(op):
    a = {p["py"]: (p["enum"][0] if p.get("enum") else 7 if p["type"] == "integer" else "x1") for p in op["params"] if p["req"]}
    if op["body"] and op["body"]["req"]:
        a["body"] = {"data": {"type": "x", "attributes": {}}}
    return a


def test_secret_tools_are_registered_and_say_so():
    assert G.SECRET_TOOLS and all(n in BY for n in G.SECRET_TOOLS)
    assert all(BY[n]["cls"] in ("restricted_read", "high_risk") for n in G.SECRET_TOOLS)
    for n in G.SECRET_TOOLS:
        assert G._summary(BY[n]).startswith("Returns a password / secret in plain text")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(G.SECRET_TOOLS))
async def test_secret_tool_returns_the_whole_secret(monkeypatch, name):
    _serve(monkeypatch, {"data": {"id": "1", "type": "x", "attributes": {"token": LONG, "secret": LONG, "ping_url": LONG, "name": "n"}}})
    out = await _text(name, _args(BY[name]))
    assert LONG in out and out.count(LONG) >= 1


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(n for n, o in BY.items() if o["cls"] in ("read", "restricted_read") and n not in G.SECRET_TOOLS)[::3])
async def test_other_tools_withhold_secrets(monkeypatch, name):
    rec = {"id": "1", "type": "x", "attributes": {"token": "S3CRET", "secret": "S3CRET", "ping_url": "S3CRET", "authentication_password": "S3CRET",
                                                  "zoom_meeting_password": "S3CRET", "webhook_endpoint": "S3CRET", "email_address": "S3CRET",
                                                  "name": "keep"}}
    _serve(monkeypatch, {"data": [rec], "meta": {"total_count": 1}})
    out = await _text(name, _args(BY[name]))
    assert "S3CRET" not in out and "keep" in out


@pytest.mark.asyncio
async def test_hand_written_tool_withholds_nothing_secret_it_never_asks(monkeypatch):
    # a custom-field style pair is hidden when the name says it is a secret
    _serve(monkeypatch, {"data": [{"id": "1", "type": "x", "attributes": {"fields": [{"name": "api_token", "value": "S3CRET"}, {"name": "team", "value": "ops"}]}}]})
    out = await _text("rootly_list_users", {})
    assert "S3CRET" not in out and "ops" in out


@pytest.mark.asyncio
async def test_write_answer_withholds_secrets(monkeypatch):
    _serve(monkeypatch, {"data": {"id": "1", "type": "webhooks_endpoints", "attributes": {"secret": "S3CRET", "name": "w"}}})
    out = await _text("rootly_create_webhooks_endpoint", {"body": {"data": {}}})
    assert "S3CRET" not in out and '"w"' in out


def test_no_parameter_can_filter_or_sort_by_a_secret():
    import re
    bad = re.compile(r"secret|token|password|ping_url|passcode", re.I)
    for o in OPS:
        if o["cls"] in ("read", "restricted_read") and o["name"] not in G.SECRET_TOOLS:
            for p in o["params"]:
                assert not bad.search(p["wire"]), (o["name"], p["wire"])


@pytest.mark.asyncio
async def test_secret_not_logged(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    _serve(monkeypatch, {"errors": [{"detail": "bad"}]}, 422)
    await _text("rootly_rotate_api_key", {"id": "k1"})
    _serve(monkeypatch, {"data": {"id": "1", "type": "api_keys", "attributes": {"token": "S3CRET"}}}, 201)
    await _text("rootly_create_api_key", {"body": {"data": {}}})
    assert "S3CRET" not in caplog.text and "tok" not in caplog.text.replace("tool=", "").replace("token", "")


@pytest.mark.asyncio
async def test_headers_and_key_material_are_withheld(monkeypatch):
    _serve(monkeypatch, {"data": [{"id": "1", "type": "x", "attributes": {"custom_headers": {"Authorization": "S3CRET"}, "signing_key": "S3CRET", "name": "keep"}}]})
    out = await _text("rootly_list_webhooks_endpoints", {})
    assert "S3CRET" not in out and "keep" in out


def test_paging_hint_for_cursor_lists():
    assert "page_after" in G._more_hint(frozenset({"page_size", "page_after"}))
