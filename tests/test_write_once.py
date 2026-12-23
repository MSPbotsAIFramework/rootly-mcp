"""Changes are sent once; every failure is worded by what is known about the change. Hand-written and generated tools alike."""
import json

import httpx
import pytest

from rootly_mcp import api_client, server
from rootly_mcp.server import create_mcp_server
from rootly_mcp.api_client import RootlyCredentials
from rootly_mcp.tools.generated_ops import OPS

HAND_WRITE = ("rootly_incidents_resolve", {"incident_id": "abc"}, "PUT", "/v1/incidents/abc/resolve")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    async def instant(*a, **k):
        return None

    monkeypatch.setattr(api_client.asyncio, "sleep", instant)
    token = server._credentials_var.set(RootlyCredentials(api_token="tok"))
    yield
    server._credentials_var.reset(token)
    monkeypatch.setattr(api_client, "_shared_http_client", None)


def _serve(monkeypatch, handler):
    seen = []

    def h(req):
        seen.append(req)
        return handler(req)

    monkeypatch.setattr(api_client, "_shared_http_client", httpx.AsyncClient(transport=httpx.MockTransport(h)))
    return seen


_MCP = []


async def _call(name, args):
    if not _MCP:
        _MCP.append(create_mcp_server(check_grant=lambda n: True))
    out = await _MCP[0].call_tool(name, args)
    content = out[0] if isinstance(out, tuple) else out
    return json.loads(content[0].text)


def _gen_write():
    return next(o for o in OPS if o["cls"] == "write" and o["method"] == "POST" and not any(p["req"] for p in o["params"]) and o["body"])


def _gen_args(op):
    return {"body": {"data": {"type": "x", "attributes": {}}}}


CASES = {
    "500": lambda r: httpx.Response(500, json={"errors": [{"detail": "boom"}]}),
    "502": lambda r: httpx.Response(502, text="bad gateway"),
    "503": lambda r: httpx.Response(503, json={}),
    "redirect": lambda r: httpx.Response(302, headers={"Location": "https://elsewhere.example/x"}),
    "empty200": lambda r: httpx.Response(200, content=b""),
    "not_json": lambda r: httpx.Response(200, text="<html>ok</html>"),
    "timeout": None,
    "disconnect": None,
}


def _handler(kind):
    if kind == "timeout":
        def h(req):
            raise httpx.ReadTimeout("slow", request=req)
        return h
    if kind == "disconnect":
        def h(req):
            raise httpx.RemoteProtocolError("closed", request=req)
        return h
    return CASES[kind]


def _targets():
    g = _gen_write()
    return [("hand", HAND_WRITE[0], HAND_WRITE[1]), ("generated", g["name"], _gen_args(g))]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(CASES))
@pytest.mark.parametrize("which", [0, 1])
async def test_unknown_outcome_is_not_retryable_and_sent_once(monkeypatch, kind, which):
    _, name, args = _targets()[which]
    seen = _serve(monkeypatch, _handler(kind))
    out = await _call(name, args)
    err = out["error"]
    assert err["retryable"] is False
    assert "may already have been carried out" in err["message"] and "Check" in err["message"]
    assert len(seen) == 1  # never re-sent
    assert all(r.method != "GET" for r in seen)


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [0, 1])
async def test_429_is_not_carried_out_and_retryable(monkeypatch, which):
    _, name, args = _targets()[which]
    _serve(monkeypatch, lambda r: httpx.Response(429, headers={"Retry-After": "1"}, json={}))
    err = (await _call(name, args))["error"]
    assert err["retryable"] is True and err["code"] == "rate_limited"
    assert "Not carried out" in err["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [0, 1])
async def test_4xx_gives_the_vendor_reason(monkeypatch, which):
    _, name, args = _targets()[which]
    _serve(monkeypatch, lambda r: httpx.Response(422, json={"errors": [{"detail": "Title can't be blank", "source": {"pointer": "/data/attributes/title"}}]}))
    err = (await _call(name, args))["error"]
    assert "Title can't be blank" in err["message"] and err["retryable"] is False and err["code"] == "invalid_argument"


@pytest.mark.asyncio
async def test_redirect_is_not_followed(monkeypatch):
    seen = _serve(monkeypatch, lambda r: httpx.Response(307, headers={"Location": "https://elsewhere.example/x"}))
    await _call(*_targets()[0][1:])
    assert [str(r.url.host) for r in seen] == [r.url.host for r in seen[:1]] and len(seen) == 1


@pytest.mark.asyncio
async def test_delete_204_is_success(monkeypatch):
    op = next(o for o in OPS if o["method"] == "DELETE" and all(p["loc"] == "path" and not p.get("enum") and p["type"] == "string" for p in o["params"]))
    _serve(monkeypatch, lambda r: httpx.Response(204))
    out = await _call(op["name"], {p["py"]: "x1" for p in op["params"]})
    assert out == {"ok": True}


@pytest.mark.asyncio
async def test_get_with_side_effect_is_not_retried(monkeypatch):
    seen = _serve(monkeypatch, lambda r: httpx.Response(500, json={}))
    client = api_client.SpecClient(api_client.RootlyClient(RootlyCredentials("tok")))
    with pytest.raises(api_client.RootlyError) as e:
        await client.request("GET", "/v1/x", side_effect=True)
    assert len(seen) == 1 and e.value.write is True


@pytest.mark.asyncio
async def test_alert_update_second_step_failure_names_the_first(monkeypatch):
    def h(req):
        if req.method == "PATCH":
            return httpx.Response(200, json={"data": {"id": "a1", "type": "alerts", "attributes": {"summary": "new"}}})
        return httpx.Response(422, json={"errors": [{"detail": "cannot acknowledge"}]})

    seen = _serve(monkeypatch, h)
    out = await _call("rootly_alerts_update", {"alert_id": "a1", "summary": "new", "status": "acknowledged"})
    assert out["partial"] is True and out["summary_updated"] is True and out["alert_id"] == "a1"
    assert "cannot acknowledge" in json.dumps(out["status_change_failed"]) and len(seen) == 2


@pytest.mark.asyncio
async def test_unexpected_failure_after_a_change_is_not_retryable(monkeypatch):
    from rootly_mcp.tools import incidents

    _serve(monkeypatch, lambda r: httpx.Response(200, json={"data": {"id": "i", "type": "incidents", "attributes": {}}}))
    monkeypatch.setattr(incidents, "single", lambda p: 1 / 0)
    err = (await _call("rootly_incidents_resolve", {"incident_id": "abc"}))["error"]
    assert err["retryable"] is False and "may already have been carried out" in err["message"]
