"""Adapter/registration tests for the spec-generated Rootly tools (SpecClient, grant gate in create_mcp_server)."""
import json

import httpx
import pytest

from rootly_mcp.api_client import RootlyClient, RootlyCredentials, SpecClient
from rootly_mcp.server import create_mcp_server
from rootly_mcp.tools.generated_ops import OPS


def _spec(handler):
    return SpecClient(RootlyClient(RootlyCredentials("tok"), http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))))


@pytest.mark.asyncio
async def test_spec_client_strips_v1_sends_bearer_and_jsonapi_body():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["req"] = req
        return httpx.Response(200, json={"data": []})

    body = {"data": {"type": "incidents", "attributes": {"title": "x"}}}
    await _spec(handler).request("POST", "/v1/incidents", params={"a": "b"}, json_body=body, headers={"Content-Type": "evil"})
    r = seen["req"]
    assert r.method == "POST" and r.url.path == "/v1/incidents" and dict(r.url.params) == {"a": "b"}
    assert r.headers["Authorization"] == "Bearer tok"
    assert r.headers["Content-Type"] == "application/vnd.api+json"
    assert json.loads(r.content) == body


@pytest.mark.asyncio
async def test_spec_client_delete_204_and_error_status_code():
    def ok(req):
        return httpx.Response(204)

    assert await _spec(ok).request("DELETE", "/v1/teams/1") is None

    def bad(req):
        return httpx.Response(422, json={"errors": [{"detail": "nope"}]})

    with pytest.raises(Exception) as ei:
        await _spec(bad).request("PUT", "/v1/teams/1", json_body={})
    assert ei.value.status_code == 422


@pytest.mark.asyncio
async def test_server_registers_generated_tools_only_behind_grant():
    names = {t.name for t in await create_mcp_server().list_tools()}
    assert not any(o["name"] in names for o in OPS)
    gated = {t.name: t for t in await create_mcp_server(check_grant=lambda n: True).list_tools()}
    served = [o for o in OPS if o["cls"] == "read"]  # only plain reads are registered (generated.SERVED)
    assert served and all(o["name"] in gated and gated[o["name"]].meta["requiresExplicitGrant"] is True for o in served)
    assert not any(o["name"] in gated for o in OPS if o["cls"] != "read")
    assert "rootly_incidents_list" in names


@pytest.mark.asyncio
async def test_spec_header_forwarded_but_auth_cannot_be_overridden():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["req"] = req
        return httpx.Response(200, json={})

    await _spec(handler).request(
        "POST", "/v1/incidents", json_body={}, headers={"Idempotency-Key": "k1", "authorization": "Bearer evil"}
    )
    assert seen["req"].headers["Idempotency-Key"] == "k1"
    assert seen["req"].headers["Authorization"] == "Bearer tok"
