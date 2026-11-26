# Project tokens: what a client of model-router-mcp has to change

For the maintainers (human or agent) of posinus, librarian and agentish.
Reasoning: `docs/adr/0011-projects-tokens-limits.md`. Contract:
`AGENTS/SPEC.md` → «Projects, tokens, limits».

**Status: announced, not live.** The router still accepts the shared
`AUTH_TOKEN` today. The switch happens in one deploy (wave A), with no
transition period: from that moment a call without a project token answers
401 until the client is updated. Prepare the change now, turn it on when the
operator hands over the token.

## What changes

1. **Each application is a project with its own token.** The token looks like
   `mrp_…`, is shown once, and is sent as `Authorization: Bearer <token>` on
   every call — on `/mcp` and on `/api/v1/*` alike. The shared `AUTH_TOKEN`,
   HTTP Basic and "no credentials on loopback" all stop working.
2. **A project may call only the models granted to it.** `list_models` and
   `GET /api/v1/registry/models` return that list and nothing else. An
   unpinned request is routed inside it.
3. **`app_url` / `app_name` are no longer the identity.** The router knows the
   project from the token and keeps its site and name on the project record.
   The fields stay in every signature and are ignored; stop relying on them,
   remove them when convenient.
4. **`external_user_id` is unchanged.** Keep sending your own end-user key.
5. **A project may have a monthly limit in roubles** (wave D; unset at first).

## New answers to handle

All in the usual error envelope (`error.code`; MCP tools carry the same facts
in the message text).

| Code | HTTP | Meaning | What the client should do |
|---|---|---|---|
| `unauthenticated` | 401 | no token, wrong or revoked | configuration fault: stop and alert, do not retry |
| `project_suspended` | 403 | project suspended, closed or expired | same |
| `model_not_allowed` | 403 | the pinned model is not granted | do not retry; ask for it (`request_change`) or pin a granted one |
| `outside_perimeter` | 403 | the project is inside-only and pinned an external provider | do not retry |
| `limit_exceeded` | 402 | the month's limit is spent; `hint` has limit, spent, period end | do not retry until the period ends or the limit is raised |
| `provider_busy` | 503 | a shared server had no free slot in time | retry after `retry_after_s` |

None of the first five is an outage of the router. A client that pages someone
on "router down" must tell them apart.

## Asking for a change (wave E)

Through the same token: MCP tools `get_project`, `request_change`,
`list_requests`, `get_request`, `reply_request`, mirrored under
`/api/v1/project`. `get_project` answers what the project may use right now,
its limit and what is spent — a client that shows a model picker or a spend
ceiling should read it instead of keeping its own copy. Answers to a request
also arrive at the project's contact address.

## Per client

### posinus (crawler, pipeline)

- Calls MCP `chat` at `http://127.0.0.1:8088/mcp/` with the shared token.
- Change: put the project token into `POSINUS_ROUTER_AUTH_TOKEN`
  (`/etc/posinus/crawler.env`) and `ROUTER_AUTH_TOKEN`
  (`/etc/posinus/pipeline.env`). No code change is required for the switch.
- Then: `collector/services/model_router.py` turns every HTTP error into
  "model router returned HTTP N". Read the codes above so a spent limit or a
  model that was not granted is reported as such.
- The grant must cover the models the evaluator, the preparer, translation and
  daypic pin or reach by hints; the operator fills it from the log, check it
  against your `.env` before the switch.

### librarian

- Calls MCP `chat` at `https://mr.wildcar.org/mcp/` from another server, with
  the shared token in `ROUTER_TOKEN`.
- Change: replace `ROUTER_TOKEN` with the project token (service env file and
  the dev `.env`; `tools/ocrbench` reads the same variable). No code change is
  required for the switch.
- Keep `external_user_id = librarian:<account_id>`. `app_url` from
  `LIBRARIAN_PUBLIC_URL` becomes redundant.
- The background pipeline retries failed pages: `model_not_allowed`,
  `limit_exceeded`, `unauthenticated` and `project_suspended` must stop the
  batch instead of being retried page by page.

### agentish

- Calls REST on `http://127.0.0.1:8088` (`/api/v1/chat`, `runs`, `blobs`,
  `decide`, `transcribe`, `tts`, `registry/models`, `usage`) with no
  credentials — it relies on the loopback exemption, which is removed.
- Change (code): `lib/router-client.ts` → `routerHeaders()` sends
  `authorization: Bearer <token>`; add `ROUTER_TOKEN` to `lib/config.ts` and
  `.env.example`; drop `ROUTER_BASIC_USER` / `ROUTER_BASIC_PASSWORD`. This is
  the only client that cannot switch by configuration alone.
- `GET /api/v1/registry/models` will return only granted models. The admin
  screen that assigns models per task therefore offers exactly what the
  project may call; a model missing there is a request to the operator, not a
  registry fault.
- `GET /api/v1/usage` answers for this project only. The family spend ceiling
  in `lib/spend.ts` keeps working on `total_usd`; a rouble limit on the router
  side, if set, is a second, independent ceiling — surface `limit_exceeded`
  to the admin rather than as a generic failure.
- Map the new codes in the place where run failures are turned into words for
  the user.

## Checklist for the switch

1. Operator creates the project, fills the grant from the log, issues a token.
2. Client is updated. agentish can deploy its header change ahead of the
   switch: on loopback the router does not look at the header today.
3. Router wave A is deployed; `AUTH_TOKEN` is removed from its `.env`.
4. Each client makes one real call and the operator finds the row under the
   project in the log.
