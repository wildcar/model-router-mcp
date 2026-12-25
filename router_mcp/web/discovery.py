"""What a caller without credentials is told (SPEC, item 50).

A program or an agent that finds this address has to learn that it is an MCP
server and how to sign in, without a token and without a person to ask. Two
open routes do that: `/llms.txt` says how to connect, and `/.well-known/*`
answers a plain 404, because an MCP client that meets a 401 looks there for
OAuth metadata and used to be redirected to the login page instead.

Neither says anything about the installation: no version, no providers, no
models, no tool list. That is behind the token, like the rest. How access is
obtained is said in one sentence, by invitation, without naming who to ask:
the open text carries no contact (ADR-0011, §7a).
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from router_mcp.domain.errors import TOKEN_HINT, NotFound
from router_mcp.projects.invites import NETWORK_WORDS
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

> An MCP server (Streamable HTTP), a REST API and an OpenAI-compatible API that route requests to AI models: chat, embeddings, images, speech. Every call needs a project token; this page is the only thing readable without one.

## Connect

- MCP endpoint: `{base}/mcp` (Streamable HTTP)
- REST API: `{base}/api/v1`
- OpenAI-compatible API: `{base}/v1` as the base URL and the project token as the API key, in any client written for OpenAI. It answers `GET /models`, `POST /chat/completions` with `stream`, `tools` and `response_format`, `POST /embeddings`, `POST /images/generations` and `POST /images/edits`.
- Authorization: the header `Authorization: Bearer <project token>` on every request, on all three. A token is static and looks like `mrp_…`.
- There is no OAuth and no client registration: `{base}/.well-known/*` answers 404. Put the header into the client's configuration.
- Network: {NETWORK_WORDS}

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

## Getting access

Access is by invitation from the administrator of this installation. Nothing here takes a request for one: there is no sign-up, no application form and no contact address on this server.

An invitation is a one-time link, `{base}/invite/<code>`, that the administrator gives to a person. Whoever holds it fills in an application there, may ask the administrator questions in a thread, and once the application is approved collects the project's token at the same link. The token is shown once.

If you are an agent and were handed such a link, read `{base}/api/v1/invite/<code>` with the same code: it is JSON and says which fields to fill in, which of them you must ask the person you work for, and what to do next. With neither a token nor a link there is nothing to do here: ask the person you work for.

## With a token

- The MCP tool `get_project`, or `GET {base}/api/v1/project`: the project and the models granted to it. Make this the first call.
- `tools/list` names the tools; `list_models` lists what the project may call. On the OpenAI-compatible API the same list is `GET {base}/v1/models`, and a name from it is what goes into `model`.
- Errors are JSON: `{{"error": {{"code", "message", "retriable", "hint"}}}}`. A 401 with the code `unauthenticated` means no token, an unknown one or a revoked one; retrying with the same header cannot succeed.
- A model that does not answer is an error, not another model: `provider_unavailable`, `provider_timeout` or, when a shared server has no free slot in time, `provider_busy` with `retry_after_s`. To let the router try another granted model, send `fallback` with the request, for example `{{"policy": "same", "max_steps": 1, "scope": "any"}}`; the answer then says which model stepped in.
- `GET {base}/api/v1/project` also says what the journal keeps of a request and for how long (`journal`), the monthly limit in roubles, and for each model `context_length` (null: the provider did not say), `max_concurrency` and `queue_timeout_s`. Free models do not count towards the limit in roubles. Too many calls in a row answer 429 with `Retry-After`.
- To replace a token: `POST {base}/api/v1/project/token` with the current one. The answer has the new token, once; the old one works until the first request with the new one.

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
