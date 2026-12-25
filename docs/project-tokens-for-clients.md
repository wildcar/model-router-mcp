# Project tokens: what a client of model-router-mcp has to change

For the maintainers (human or agent) of posinus, librarian and agentish.
Reasoning: `docs/adr/0011-projects-tokens-limits.md`. Contract:
`AGENTS/SPEC.md` → «Projects, tokens, limits».

**Status: live since 2026-11-26, 18:18 UTC.** The router takes project tokens
only. A call without one answers 401 until the client is switched; there was
no transition period. Get your token from the operator.

Since 2026-12-02 a new project comes in by invitation: the operator sends a
one-time link, you (or your agent) fill in an application at it, and once it
is approved the token is collected at the same link, once. The operator does
not see the token. `AGENTS/SPEC.md` → «Invitations».

## What changes

1. **Each application is a project with its own token.** The token looks like
   `mrp_…`, is shown once, and is sent as `Authorization: Bearer <token>` on
   every call — on `/mcp`, on `/api/v1/*` and on `/v1/*` alike. The shared `AUTH_TOKEN`,
   HTTP Basic and "no credentials on loopback" all stop working.
2. **A project may call only the models granted to it.** `list_models`,
   `GET /api/v1/models`, `/registry/models`, `/registry/tree` and
   `/capabilities` return that list and nothing else. An unpinned request is
   routed inside it, and a fallback policy substitutes only from it. A model is
   granted as a pair, provider and model id: `run_cli` needs the engine
   (`codex-cli` / `claude-cli`) granted like any other model, and with a
   project token the `model` parameter of the claude engine is refused: the
   engine runs its default model.
3. **`app_url` / `app_name` are no longer the identity.** The router knows the
   project from the token and keeps its site and name on the project record.
   The fields stay in every signature and are ignored; stop relying on them,
   remove them when convenient.
4. **`external_user_id` is unchanged.** Keep sending your own end-user key.
5. **What a token cannot do.** It reads its own spend (`get_usage`,
   `GET /api/v1/usage`) and its own runs, and nothing of anybody else's. The
   journal, the registry's edit endpoints and everything under «Подключения»
   are the operator's and answer `operator_only`. A `client_request_id` is
   unique inside your project.
6. **A project may have a monthly limit in roubles.** The month is the
   calendar one, in UTC. `get_project` / `GET /api/v1/project` say `limit_rub`
   (null: none), `spent_rub`, `limit_left_rub` and `period_end`; every finished
   run carries `cost_rub` beside `cost_usd`. When the limit is spent, models
   that cost money answer `limit_exceeded` until the next month, and models
   that are free (the ones served inside the installation) keep answering.
   The project's contact address gets a letter at 80 and at 100 per cent.

## A client written for OpenAI (since 2026-12-21)

An application that already calls the OpenAI API, or a gateway that copies it
(BotHub, OpenRouter), needs no router-specific code. Change two settings:

| Setting | Value |
|---|---|
| base URL | `https://<router>/v1` |
| API key | the project token, `mrp_…` |

```python
from openai import OpenAI

client = OpenAI(base_url="https://<router>/v1", api_key="mrp_…")
client.models.list()                       # what the project may call
client.chat.completions.create(
    model="gpt-4.1-mini",                  # a name from the list
    messages=[{"role": "user", "content": "ping"}],
    stream=True,
)
```

- **`model`** is a name from `GET /v1/models`: the registry's model id. An id
  that two of your connections serve is listed as `provider/model`, once per
  connection; pick the server by picking the name. Moving to another provider
  or a local model is a change of this one string.
- **Closing a stream early does not cancel the run.** The model writes its
  answer to the end and the project is charged for all of it, as the provider
  charges the router. Use `max_tokens` to bound an answer.
- **Served:** `GET /v1/models`, `POST /v1/chat/completions` with `stream`,
  `tools` / `tool_choice`, `response_format`, pictures in `messages`, and the
  usual sampling parameters. Streaming and function calls are real on models
  of an OpenAI-compatible connection. A model on a built-in adapter answers
  text, and a request with `tools` to it is refused with
  `unsupported_parameter` instead of being answered in prose. So is a history
  with pictures or tool turns sent to a model that reads plain text.
- **Embeddings:** `POST /v1/embeddings` with `input` (a string, a list, token
  ids), `dimensions`, `encoding_format`. `GET /v1/models` marks these models
  with the task `text-to-embeddings`. Name the model always, and keep it:
  vectors of two models cannot be compared, so the router never substitutes one
  (`fallback` is refused), and a change of model means indexing again.
  LangChain's `OpenAIEmbeddings` sends OpenAI's own token ids by default, which
  mean nothing to another model: set `check_embedding_ctx_length=False`.
- **Pictures:** `POST /v1/images/generations` and `POST /v1/images/edits`
  (`client.images.generate`, `client.images.edit` with `image`, `mask`).
  `GET /v1/models` marks these models with `text-to-image` and
  `image-to-image`. The answer is `b64_json` unless you ask for
  `response_format="url"`: that link is signed and lives for minutes, so
  download the picture at once. If the provider keeps the picture on its own
  host, you get its link in `url` whatever you asked for: read both fields.
  `size`, `quality` and the like depend on the model, and what was not used is
  named in `x_router.ignored_params`. Set a client timeout of a few minutes.
- **Not served:** audio, the Responses API. They answer
  404; keep calling `/api/v1` or MCP for speech.
- **`user`** is your end-user key, the same thing as `external_user_id`.
- **Errors** arrive as OpenAI's clients expect them
  (`{"error": {message, type, code}}`), so the SDK raises its usual
  exceptions: 401 `AuthenticationError`, 403 `PermissionDeniedError`, 402 for
  a spent limit. `error.code` is the router's code from the table below, and
  the router tells the SDK not to retry a refusal.
- **Where a call went:** `x_router` in the answer (`log_id`, `provider`,
  `model_id`, `cost_rub`, `fallback`) and the header `x-request-id:
  mr-<log_id>`. Quote the number to the operator.

Details: `AGENTS/SPEC.md` → «The OpenAI-compatible API (54)».

## Check your token first

A caller that has no token yet reads `https://<router>/llms.txt`: it is open
and says where `/mcp` is, which header to send and that access is by the
operator's invitation. Every
401 points there (`hint.see`).

```bash
curl -s -H "Authorization: Bearer $TOKEN" https://<router>/api/v1/project
```

or the MCP tool `get_project`. Both answer the project's name, state and the
granted models as `{provider, model_id, tasks, is_active}`. If the list lacks a
model your code pins, tell the operator before the switch, not after.

The same answer has `journal` (what the router keeps of a request, for how long,
who reads it) and, for each model, `context_length`, `max_concurrency` and
`queue_timeout_s`; null means unknown for the first and no cap for the others.

## Replacing a token

```bash
curl -s -X POST -H "Authorization: Bearer $TOKEN" https://<router>/api/v1/project/token
```

The answer has the new `token`, once. Write it into the configuration and make
any request with it: that request revokes the old token. Until then the old one
works, and if the answer was lost, ask again with it. A leaked token is live
until the new one is used, so do not leave the second step for later. With no
token at all, ask the operator.

## New answers to handle

All in the usual error envelope (`error.code`; MCP tools carry the same facts
in the message text, as `[code=… log_id=…]`).

| Code | HTTP | Meaning | What the client should do |
|---|---|---|---|
| `unauthenticated` | 401 | no token, wrong or revoked | configuration fault: stop and alert, do not retry |
| `project_suspended` | 403 | project suspended, closed or expired | same |
| `operator_only` | 403 | the endpoint is not for projects | a bug in the client: it calls an administrative endpoint |
| `model_not_allowed` | 403 | the pinned model is not granted, or the grant has no model for the task | do not retry; ask the operator or pin a granted one. A `fallback` policy does not get around it |
| `outside_perimeter` | 403 | the provider is beyond the project's perimeter (`hint.perimeter`) | do not retry |
| `limit_exceeded` | 402 | the month's limit is spent and the model can cost money; `hint` has `limit_rub`, `spent_rub`, `period_end`, `resets_at` | do not retry until `resets_at` or until the operator raises the limit; a free model served inside the installation still answers |
| `provider_busy` | 503 | a shared server had no free slot in time; nothing was sent or charged | retry after `retry_after_s` (also the `Retry-After` header), or set a `fallback` on another provider |
| `unsupported_parameter` | 400 | `tools` or a JSON `response_format` sent to a model whose adapter cannot pass it on | pick a model on an OpenAI-compatible connection, or drop the parameter |
| `stream_interrupted` | 502 | the provider stopped in the middle of a streamed answer | the text received so far is incomplete; ask again |

None of these except `provider_busy` is an outage of the router. A client that
pages someone on "router down" must tell them apart.

## Asking for a change

Through the same token: MCP tools `request_change`, `list_requests`,
`get_request`, `reply_request`, `withdraw_request`, mirrored under
`/api/v1/project/requests`.

```bash
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  https://<router>/api/v1/project/requests \
  -d '{"kind": "models", "models_add": [{"provider": "bothub", "model_id": "gpt-4.1-mini"}], "message": "summaries of letters"}'
```

`kind` is `models`, `limit` (`limit_rub`, null for no limit) or `message` (a
question in words, when you do not know the model's name). A person decides, so
do not poll in a loop: read `get_request` later. `status: "changed"` means
approved with edits, compare `granted` with `asked`. Decisions also arrive at
the project's contact address. A program must not open requests on its own
because it met a `model_not_allowed`: that is for the person who runs it.

A client that shows a model picker should read `get_project` instead of keeping
its own copy.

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

1. Router wave A is deployed. From this moment the three clients answer 401.
   (Projects live in the new tables, so they cannot be created before it.)
2. Operator, in the console under «Проекты»: creates the project, attaches the
   application's old log rows to it («Старые записи журнала»: posinus and
   librarian are found by their `app_url`, agentish by its `x-router-client`
   label), adds the models those rows ran on, issues a token.
3. Client gets the token and is switched. agentish can deploy its header change
   ahead of step 1: on loopback the old router does not look at the header.
4. Each client checks `get_project`, makes one real call, and the operator
   finds the row under the project in the journal (filter «Проект»).
5. `AUTH_TOKEN` and `WEB_AUTH_TRUST_LOOPBACK` may be removed from the router's
   `.env` at any time: they are ignored, and startup says so in the log.
