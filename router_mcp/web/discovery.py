"""What a caller without credentials is told (SPEC, item 50).

A program or an agent that finds this address has to learn that it is an MCP
server and how to sign in, without a token and without a person to ask. Two
open routes do that: `/llms.txt` says how to connect, and `/.well-known/*`
answers a plain 404, because an MCP client that meets a 401 looks there for
OAuth metadata and used to be redirected to the login page instead.

Neither says anything about the installation: no version, no providers, no
models, no tool list. That is behind the token, like the rest.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from router_mcp.domain.errors import TOKEN_HINT, NotFound
from router_mcp.web.views import error_response

LLMS_PATH = "/llms.txt"
WELL_KNOWN_PREFIX = "/.well-known/"

discovery_router = APIRouter()

# A name or an IPv4 address with an optional port. Anything else in `Host` is
# not echoed into the text: the addresses then stay relative.
_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(?::\d{1,5})?")


def public_base(request: Request) -> str:
    """`https://name` as the caller typed it, or "" when `Host` is not a plain name."""
    host = request.headers.get("host", "")
    if not _HOST.fullmatch(host):
        return ""
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
    return f"{'https' if scheme == 'https' else 'http'}://{host}"


def llms_txt(base: str) -> str:
    return f"""# Model Router

> An MCP server (Streamable HTTP) and a REST API that route requests to AI models: chat, images, speech. Every call needs a project token; this page is the only thing readable without one.

## Connect

- MCP endpoint: `{base}/mcp` (Streamable HTTP)
- REST API: `{base}/api/v1`
- Authorization: the header `Authorization: Bearer <project token>` on every request, on both. A token is static and looks like `mrp_…`.
- There is no OAuth and no client registration: `{base}/.well-known/*` answers 404. Put the header into the client's configuration.

A client configuration, in the form most MCP clients read:

```json
{{
  "mcpServers": {{
    "model-router": {{
      "type": "http",
      "url": "{base}/mcp",
      "headers": {{"Authorization": "Bearer mrp_…"}}
    }}
  }}
}}
```

## Getting a token

A token is issued by the operator of this installation in the web console (`{base}/login`, section «Проекты»), one project per application, and is shown once. It cannot be obtained through the API: if you are an agent without one, ask the person you work for.

## With a token

- The MCP tool `get_project`, or `GET {base}/api/v1/project`: the project and the models granted to it. Make this the first call.
- `tools/list` names the tools; `list_models` lists what the project may call.
- Errors are JSON: `{{"error": {{"code", "message", "retriable", "hint"}}}}`. A 401 with the code `unauthenticated` means no token, an unknown one or a revoked one; retrying with the same header cannot succeed.

## Without a token

- `GET {base}/health`: liveness only.
"""


@discovery_router.get(LLMS_PATH, include_in_schema=False)
async def llms(request: Request) -> PlainTextResponse:
    return PlainTextResponse(llms_txt(public_base(request)))


@discovery_router.api_route(
    WELL_KNOWN_PREFIX + "{rest:path}", methods=["GET", "POST"], include_in_schema=False,
)
async def well_known(rest: str) -> JSONResponse:
    return error_response(NotFound(
        "Nothing is published here. This server has no OAuth: it takes a static "
        f"project token, see {LLMS_PATH}",
        hint=TOKEN_HINT,
    ))
