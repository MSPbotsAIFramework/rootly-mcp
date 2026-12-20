# Copyright 2026 MSPbots.ai
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Single-resource lookups using fields from existing alert and severity lists."""

from typing import Annotated
from mcp.types import ToolAnnotations
from pydantic import Field
from ..api_client import RootlyError
from ._common import run_tool

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)


def register(mcp, client_factory):
    def read(category):
        return mcp.tool(
            annotations=READ,
            meta={
                "category": category,
                "tags": ["rootly", category],
                "requiresExplicitGrant": False,
            },
        )

    async def lookup(name, path, fields):
        async def action(client):
            try:
                data = await client.get(path)
            except RootlyError as exc:
                raise RootlyError(exc.status_code, "Rootly lookup failed") from None
            except ValueError:
                raise RootlyError(502, "Invalid Rootly response") from None
            row = data.get("data") if isinstance(data, dict) else None
            attrs = row.get("attributes") if isinstance(row, dict) else None
            if not isinstance(attrs, dict) or not isinstance(row.get("id"), str):
                raise RootlyError(502, "Invalid Rootly resource")
            return {
                "id": row["id"],
                **{
                    k: attrs[k]
                    for k in fields.split()
                    if type(attrs.get(k)) in (str, int)
                },
            }

        return await run_tool(name, client_factory, action)

    @read("alerts")
    async def rootly_alerts_get(
        alert_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")],
    ) -> str:
        """Get one alert's status and short ID by alert ID."""
        return await lookup(
            "rootly_alerts_get", f"alerts/{alert_id}", "short_id status"
        )

    @read("org")
    async def rootly_org_severities_get(
        severity_id: Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,128}$")],
    ) -> str:
        """Get a severity name, slug and position by UUID or slug."""
        return await lookup(
            "rootly_org_severities_get",
            f"severities/{severity_id}",
            "name slug position",
        )
