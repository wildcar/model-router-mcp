# ADR-0011: A project is the caller — its own token, its own models, its own limit

**Status:** Accepted (owner, 2026-11-26). Waves A, B and C are implemented
(2026-11-26 to 2026-11-28), and so are invitations (section 7a) and wave D
(both 2026-12-02), and waves E, F and G (all 2026-12-23).
**Date:** 2026-11-26
**Deciders:** wildcar, with the agent
**Scope:** new `router_mcp/projects/` (records, tokens, requests, limits),
`app.py` (one auth gate for `/mcp` and `/api/v1`), `routing/router.py`
(allowlist, perimeter, limit, per-provider queue), `storage/database.py`
(new tables, `request_logs.project_id`, `cost_rub`), `accounting/` (currency,
rent allocation), a generic `adapters/openai_compat.py` with instances from
`service_providers`, `notify/` (letters to a project), `mcp_server/tools.py`
and `web/api.py` (project-facing tools), console screens «Проекты» and
«Заявки», `deploy/macos/`. Client side: posinus, librarian, agentish
(`docs/project-tokens-for-clients.md`).

---

## Context

The router is about to get a second installation, inside a closed network, on
a macOS host. There its providers are model servers inside the perimeter (an
Ollama on the router's own host, and servers — probably vLLM — whose first job
is something else, the router being a guest on them) and BotHub for the global
models. The personal installation keeps serving posinus, librarian and
agentish.

What the code has today does not carry that:

- **One token for everybody.** `/mcp` checks a single `AUTH_TOKEN`
  (`McpBearerAuthMiddleware`). `/api/v1` is behind the console login, and a
  request arriving on loopback passes with no credentials at all
  (`WEB_AUTH_TRUST_LOOPBACK`).
- **An application is a string.** `app_url` / `app_name` come from the caller,
  are logged in `request_logs.app` and are explicitly untrusted (SPEC 36).
  There is no record of an application, so nothing can be granted to one.
- **No limits and no access list.** Whoever passes the token calls any active
  model; automatic selection and the fallback ladder range over the whole
  registry.
- **One adapter class is one provider**, wired in `bootstrap._build_adapters`
  from `.env`. Three servers speaking the same protocol would need three
  classes.
- **Money is dollars**, per request. A server rented by the month costs the
  same whether it answered once or a million times, and the only trace of that
  idea is the unused `subscriptions` hook.
- **Notifications go to the operator**, about failures. Nobody else has an
  address.
- **Deployment is systemd + nginx** on Ubuntu.

How the three current clients call (read from their repositories on
2026-11-26):

| Client | Surface | Credentials today | Identity sent |
|---|---|---|---|
| posinus | MCP, `http://127.0.0.1:8088/mcp/`, tool `chat` | shared `AUTH_TOKEN` | `app_url=https://wildcar.org`, `app_name` |
| librarian | MCP, `https://mr.wildcar.org/mcp/` from another server, tool `chat` | shared `AUTH_TOKEN` | `app_url`, `external_user_id=librarian:<account>` |
| agentish | REST `/api/v1/*` on loopback (`chat`, `runs`, `blobs`, `decide`, `transcribe`, `tts`, `registry/models`, `usage`) | none (loopback trust; optional Basic) | `x-router-client: agentish` |

Decisions already taken by the owner in conversation (2026-11-26): one code
base and no installation-specific behaviour; no "kind" of project; no
transition period for the shared token — a short outage is acceptable and the
clients get a written instruction; limits are in roubles; local servers have no
limit but their monthly rent is spread over consumers, and so are OAuth
subscriptions; a project files requests and talks through its token; the
console stays on htpasswd.

## Decision

### 1. Project

A **project** is who is calling: an application, or one person trying a set of
models before a future piece of work. There is no type field — a trial is a
project with few models, a small limit and, optionally, an end date.

```
projects          id (slug), name, contact_email, status (active|suspended|closed),
                  perimeter_only, limit_rub (NULL = none), alert_thresholds ("80,100"),
                  all_models (console/operator projects only), expires_at (NULL = never),
                  app_url, app_name, created_at
project_tokens    id, project_id, token_hash (sha256), prefix, label,
                  created_at, last_used_at, revoked_at
project_models    project_id, service_provider_id, model_id, granted_at, granted_by
project_requests  id, project_id, kind (models|limit|message), payload_json,
                  status (open|approved|changed|rejected|withdrawn),
                  resolution_json, resolved_by, created_at, resolved_at
project_messages  id, request_id, author (project|admin), text, created_at
request_logs      + project_id
```

A token is `mrp_` + 32 random bytes (url-safe), shown once in the console and
stored as a hash; several may be live at once so a rotation needs no downtime.
`app_url` / `app_name` move onto the project record: they are what the router
tells a provider that asks who the app is (OpenRouter's `HTTP-Referer` /
`X-Title`). The request-level fields stay in every signature so existing calls
do not fail validation, and are ignored. `external_user_id` is unchanged — it
is the project's own key for its own end users.

### 2. One gate

Every client call carries `Authorization: Bearer <project token>`, on `/mcp`
and on `/api/v1/*` alike. `AUTH_TOKEN` and the loopback exemption are removed.
The middleware resolves the token to a project and publishes it in a
ContextVar (the mechanism `domain/progress.py` already uses), so MCP tools and
REST handlers read the same thing.

The console keeps its session cookie. A console session is the operator; runs
started from «Прогон» are booked to a built-in project `console`
(`all_models`, no limit). A project token is refused (403) on operator
endpoints: registry edits, providers, retention, notifications, project
administration.

Errors, in the existing envelope: `unauthenticated` (401), `project_suspended`
(403; also an expired project), `model_not_allowed` (403), `outside_perimeter`
(403), `limit_exceeded` (402, not retriable, `hint` carries limit, spent and
the day the period ends).

### 3. One place where it is enforced

All entry points converge on `ModelRouter.resolve` / `dispatch`, and that is
where a project's grant applies:

- the candidate set for automatic selection **and** for the fallback ladder is
  the project's `project_models`, never the registry — a fallback that leaves
  the grant is the leak this ADR exists to prevent;
- a pinned pair outside the list is `model_not_allowed`, with a hint naming the
  request tool;
- the project's `perimeter` removes every provider beyond it before anything
  else is considered, and a pinned pair out there is `outside_perimeter`
  (amended 2026-12-23, owner: three perimeters, `internal` < `national` <
  `foreign`; the first version had the flag `perimeter_only`);
- the month's spend is compared with `limit_rub` before the provider is
  called. One request can overshoot; that is stated, not hidden.

Reads are narrowed the same way for a project token: `list_models`,
`/registry/models`, `/registry/tree`, `/capabilities`, `/plan`, `get_usage`,
`/usage` answer about that project only.

### 4. Providers are rows, and a row says where it lives

A generic OpenAI-compatible adapter (`/chat/completions`, `/models`,
`/images/generations`, `/images/edits`) is instantiated once per
`service_providers` row whose `adapter = 'openai-compat'`. The row gains:

```
perimeter        internal | national | foreign   (until 2026-12-23: internal | external)
currency         USD | RUB
cost_factor      default multiplier on a provider-reported sum; a registry row
                 may carry its own (NULL = none known)
max_concurrency  how many requests the router sends at once (NULL = unbounded)
queue_timeout_s  how long a request may wait for a slot
load_probe       none | vllm | ollama
priority         value sent as the request's priority where the server takes one
```

Rows are created in the console. The key is never stored in SQLite: the adapter
reads `PROVIDER_<ID>_API_KEY` from the environment, and a server with no key
has none. BotHub is one such row (its OpenAI gateway, `external`); each local
server is another (`internal`). The existing adapters stay as they are and get
`perimeter = foreign`, except `local` (`internal`) and `yandex` (`national`).

A registry row gains `default_params`: a JSON object merged into the payload
under whatever the caller sent, human-only like `input_map`. The first case is
a self-hosted Qwen that writes its reasoning into `message.content` unless the
request carries `chat_template_kwargs: {"enable_thinking": false}` — a switch
no caller should have to know, and one `extra_params` cannot express because
it is an allowlist of names, not a value.

**BotHub, measured with a live key (2026-11-26, three chat requests).**

- The answer has OpenRouter's shape: `id: gen-…`, `provider`,
  `native_finish_reason`, and a `usage` block with `cost`, `is_byok`,
  `cost_details.upstream_inference_cost` and the cached / reasoning token
  split. `adapters/base.openai_shaped_usage` already reads it.
- `usage.cost` is the **upstream list price in dollars**: 176 prompt and 17
  completion tokens on gpt-4.1-mini came back as 0.0000976, which is
  176 × $0.40/M + 17 × $1.60/M to the digit. It is not what BotHub debits.
- What BotHub debits is nowhere in the API: no balance, credits, key or usage
  route answers under the gateway, and `GET /models` (313 entries) carries
  context lengths and no prices.
- `GET /images/models` (55 entries) publishes, per model, whether it takes an
  input image, the field for it, mask support and the parameters with their
  enums and ranges — the same material Replicate's OpenAPI schemas give, so
  image rows can be mapped the same way.
- Every answer carries `x-ratelimit-limit: 90` and `-remaining`.

**The same three requests in the account's statement** (export from the
BotHub cabinet, 2026-11-26). BotHub debits in its own unit, caps, and prints
the rouble sum beside it:

| Request | Upstream, USD | Debited, caps | Statement, RUB | Caps per upstream dollar |
|---|---|---|---|---|
| gpt-4.1-mini, 176 + 17 tokens | 0.0000976 | 27.38778 | 0.0059 | 280 612.5 |
| gpt-4.1-mini, 12 + 2 tokens | 0.000008 | 2.2449 | 0.0005 | 280 612.5 |
| deepseek-chat, 185 + 20 tokens | 0.000068193 | 47.83952 | 0.0103 | 701 531.25 |

- The debit is proportional to `usage.cost` to the last digit, so the
  provider's own figure is a sound base — but **the multiplier is per model**:
  deepseek-chat costs exactly 2.5 times more caps per upstream dollar than
  gpt-4.1-mini. One factor for the whole provider would be wrong by that
  much.
- A cap is worth about 0.000215 RUB on this account (between 0.0002143 and
  0.0002163; the statement rounds roubles to four places) — roughly 4 650 caps
  to the rouble. The owner expects the rate to depend on the account's status;
  the current one is taken.
- In roubles per upstream dollar: about 60.4 for gpt-4.1-mini and about 151
  for deepseek-chat.

So the BotHub provider row has `currency = RUB`, and each registry row carries
its own `cost_factor` in roubles per unit of `usage.cost`. A request is booked
as `usage.cost × cost_factor`, natively in roubles, with `cost_source =
'provider'`; `usage.cost` itself stays in `provider_cost_usd`. A row with no
factor falls back to the provider's default and is `'estimated'`; with
neither it is `unpriced`, like any row without a rate. A factor is one number
per model, read off one statement line, and it covers cached and reasoning
tokens without a rate for each — which is why it is preferred here to typing
per-token rouble prices. Only granted models need one. The catalog scope is
`browse` (ADR-0008): a market of three hundred ids is asked, not mirrored.

The statement export carries, per request, the time, model id, token counts,
caps and roubles. Reading it back into the router (match by time, model and
tokens; derive factors; flag drift) would replace the hand comparison. Not
designed here.

Internal providers are called with `trust_env=False`: a host may carry proxy
variables for other software, and a request to a server inside the perimeter
must never be handed to a proxy.

### 5. The owner of a server goes first

Some local servers exist for another job; the router is a guest on them.
Three mechanisms, weakest assumption first:

1. **A cap and a queue in the router.** At most `max_concurrency` requests per
   provider are in flight; the rest wait (a «ждём свободный слот» step, as the
   `local` adapter already draws) up to `queue_timeout_s`, then fail as
   `provider_busy` (503, retriable, `retry_after_s`) — which a fallback policy
   may act on, inside the project's grant.
2. **Looking before sending.** `load_probe = vllm` reads the server's
   `vllm:num_requests_waiting` gauge; while the owner's own queue is not empty
   the router's request keeps waiting in the router. Ollama publishes no queue,
   only the loaded models (`/api/ps`), so there the cap is all there is.
3. **Telling the server.** A vLLM started with `--scheduling-policy priority`
   serves lower numbers first; the adapter then sends the row's `priority`.
   The first server described to us runs the default policy with a small fixed
   number of parallel sequences shared with its owner's application, so this
   needs its owner to restart it with the flag. Until then 1 and 2 are the
   whole mechanism, and `max_concurrency` is set below the server's own
   parallelism so the owner always has a free sequence.

An Ollama configured to hold one model in memory serves one request at a
time, and a router request for a different model evicts the one its other
users had loaded (seconds to reload). That is accepted and written on the
provider card; a cap of 1 keeps it from becoming a pile-up.

### 6. Roubles, and rent

- A provider prices in its own `currency`; registry rates are in that
  currency. `request_logs.cost_usd` keeps its meaning and all existing reports.
  A new `cost_rub` is written on every row: the native figure for a rouble
  provider, the dollar figure at that day's rate otherwise. The rate comes from
  `fx_rates(date, usd_rub, source)` — the Central Bank's daily rate, fetched
  once a day, with a manual value in the console as the fallback when the fetch
  fails. Limits and alerts read `cost_rub` only.
- **Rent** is not a per-request price. `subscriptions` becomes the record of a
  monthly payment for a provider (a rented server, an OAuth subscription):
  `monthly_cost`, `currency`, `allocation_basis` (`tokens` | `seconds` |
  `requests` | `notional_cost`), `router_share` (the part of the rent that
  belongs to traffic through the router; the rest is the server's own work).
  Closing a month writes `rent_allocations(period, provider, project, units,
  share, amount_rub)`: each project's part of `monthly_cost × router_share`,
  proportional to its units. During the month the console shows the running
  estimate. A provider with no subscription row costs zero, as `local` does.
- Rent is reported beside spend and **never counted against `limit_rub`**: the
  owner's rule is that local models have no limit, and an allocation that
  changes when a neighbour works more is not something a project can budget.
- Requests to a rented provider are logged at zero with `cost_source =
  'rent'`, so they are told apart from a free model and from a missing rate.

### 7. Requests and the feedback channel

A project asks through its token:

| MCP tool / REST | Does |
|---|---|
| `get_project` / `GET /api/v1/project` | name, granted models, limit, spent this month, period end, open requests |
| `request_change` / `POST /api/v1/project/requests` | `kind`, `models_add[]`, `models_remove[]`, `limit_rub`, `message` |
| `list_requests`, `get_request` / `GET …/requests[/{id}]` | status, resolution, the thread |
| `reply_request` / `POST …/requests/{id}/messages` | a message in the thread |

The operator works a queue in the console («Заявки», with a counter in the
navigation). A request opens as *now* against *asked*. Four actions: approve as
asked, approve with edits (the operator changes the list or the number before
applying — status `changed`), reject with a reason, reply with a question.
Applying is one transaction over `project_models` / `projects.limit_rub`, and
`resolution_json` records what was actually granted. A change the operator
makes on the project card without a request is stored as a request opened and
resolved by the operator, so a project has one history of how its grant
changed.

Letters to `contact_email` (the existing SMTP sender): request received,
replied to, resolved; a spend threshold crossed (once per threshold per
period); a token issued or revoked (never the token itself); a project about to
expire. The operator hears about a new request through the existing channels.

### 7a. Invitations: how a project that does not exist yet asks (2026-12-02)

Section 7 is for a project that already has a token. How the project itself
comes to be was not designed: the operator created it in the console and passed
the token on by hand, through a messenger. Decided with the owner on
2026-12-02, built the same day, ahead of wave D, because there is nothing to
test a limit on until projects exist.

**No open application.** An earlier draft had a form anyone could fill in. The
personal server is reachable from the internet, and an open form there is a
queue anyone can flood and, the moment it confirms by mail, a way to make this
server write to strangers. So nobody can ask the service for access. What the
service says without a token (`/llms.txt`, the login page) is one sentence:
access is by invitation from the administrator. It names no person and no
address; how to reach the administrator is known to whoever should have an
invitation.

**The invitation.** The administrator issues a one-time link,
`/invite/<code>`, to someone they already decided to talk to. The code is
`mri_` + 32 random bytes, shown once and stored as a hash, like a token. It
lives 7 days by default (1 to 90), can be extended, replaced (the old link
dies, the application and the thread stay) or revoked. The holder of the link
fills in an application, may ask the administrator questions in a thread, and
once the administrator approves collects the project's token at the same link,
once. The administrator never sees the token; no letter carries it; the
service writes to nobody.

```
project_invites          id, code_hash, prefix, status, note, offered_json,
                         application_json, resolution_json, project_id, created_by,
                         created_at, expires_at, submitted_at, resolved_by,
                         resolved_at, claimed_at
project_invite_messages  id, invite_id, author (applicant|admin), author_name,
                         text, created_at
```

`status`: `open` (being filled in) → `submitted` → `approved` (the project
exists, the token is not collected) → `claimed`; or `rejected`; or `revoked`.
A live link past `expires_at` answers `invite_expired` (410); a revoked one
answers exactly like a code that never existed (404).

**Both sides are worked by a program as well as by hand.** This was the
owner's requirement: an invitation is prepared and an application is processed
by a model too, asking a person only what it cannot know.

- The administrator's side is `/api/v1/invites` under the console session:
  issue, edit (note, deadline, offered models, any field of the application),
  reply, approve, reject, revoke, new link. The «Приглашения» screen is built
  on these calls and adds nothing to them, so an agent signed in to the
  console does the same work and asks the administrator what it lacks. A
  project token is refused (`operator_only`).
- The applicant's side is `/api/v1/invite/<code>`, with the code as the only
  credential: read (fields, offered models, the draft, the thread, the state,
  the actions allowed now and the next step in words), save the draft in
  parts, ask, submit, collect the token. Every field is marked `person` or
  `either`: what an agent must ask the person it works for and what it may
  work out itself. `/invite/<code>` is the same thing as a page for a person:
  plain forms and no script, because the console's modules are behind the
  sign-in.

**What an applicant sees of the installation** is what the administrator put
into the invitation: the models offered, with their tasks and whether each is
inside the perimeter. Nothing else, so the rule "no map before the token"
holds for everyone who was not invited. With no models offered the applicant
describes the work in words and the administrator picks.

**Approval** creates the project and its grant in one call and records what
was actually granted next to what was asked; the administrator's edits to any
field win. It is always a separate act: an invitation that was filled in does
not turn into a token by itself. No token is issued at approval. The holder
collects it; the state changes to `claimed` under the write lock before the
token is issued, so two requests at the same moment get one token between
them.

**Guards.** A wrong code is counted per client address; after ten in ten
minutes that address is not looked up at all (429). A body is read up to
64 KB. An invitation carries at most 50 messages from the applicant, 4000
characters each. A notice to the administrator's channels (submitted, a new
message, token collected) is throttled per invitation and carries nothing the
applicant typed. The page sends `no-store`, `no-referrer` and a
Content-Security-Policy that loads its two stylesheets and nothing else.

**Accepted.** The code travels in an address, so the web server in front
writes it to its access log; the application's own log does not (the path is
masked, `uvicorn.access` is quiet). A link is short-lived and is spent when
the token is collected. Letters to `contact_email` remain wave E.

**How this meets wave E.** These are tables of their own, not the
`project_requests` / `project_messages` of section 1: a request there belongs
to a project and an invitation has none yet. After approval the invitation row
carries `project_id`, and when «Заявки» is built it shows the invitation's
application and thread as the first entry of that project's history.

### 8. A second installation, on macOS

The target is an Apple Silicon Mac that already runs other services under
launchd. Its inventory stays with the operator, not in this repository.

- `deploy/macos/`: a LaunchDaemon template running as an unprivileged working
  account, an install script (render the template, bootstrap, the
  application-firewall rule for the Python binary, health check), and an
  update script (`git pull`, `uv sync`, `launchctl kickstart -k`, wait for
  `/health`). The service must come back after an unattended reboot.
- Python is pinned by `uv` (3.12, what the project is tested on), not
  whatever the system ships.
- The port is a setting, as today; the default 8088 stays.
- `deploy/fetch-models.sh` uses `sha256sum`, which macOS lacks; it learns
  `shasum -a 256`.
- The Ubuntu artefacts stay where they are. Nothing in `router_mcp/` branches
  on the platform.

### Order of work

| Wave | Content | Personal server after it |
|---|---|---|
| A | projects, tokens, the gate, `project_id`, allowlist enforcement, narrowed reads, «Проекты» | cut over: three projects + `console`, clients switch to their tokens |
| B | `openai-compat` instances, `perimeter`, BotHub, Ollama | unchanged |
| C | `deploy/macos/`, first start on the mini | unchanged |
| D | currency, `cost_rub`, `limit_rub`, threshold letters | limits available, unset |
| 7a | invitations: one-time links, the application, the thread, «Приглашения» (built 2026-12-02, ahead of D) | available; a new project comes in by invitation |
| E | requests, thread, «Заявки», letters | available |
| F | cap, queue, load probe, priority | unchanged (no capped providers) |
| G | rent, month close; OAuth subscriptions on the same mechanism | codex/claude subscriptions allocatable |

The cut-over in wave A: the operator creates the projects, fills each grant
from the log («модели, которые это приложение вызывало»), hands over the
tokens; old rows are attached to a project by their `app` value. Between the
deploy and each client's own change that client gets 401.

### Wave A as built (2026-11-26)

Where the code settled something this document left open, or went a step
aside from it:

- **`/mcp` is never open.** It takes a project token even on an installation
  whose console has no login. Only `/api/*` falls back to "the operator" there,
  and only because a console without a login is already open to whoever
  reaches the port.
- **The two retired settings still load.** `AUTH_TOKEN` and
  `WEB_AUTH_TRUST_LOOPBACK` are in every deployed `.env`, and an unknown key
  stops the service from starting. They stay declared, are read by nothing,
  and startup warns about each.
- **A project token is closed out by default.** A route is operator-only
  unless its handler is marked; the new code is `operator_only` (403). A test
  pins the marked set against the route table.
- **An unknown id and an ungranted one are the same answer** for a project,
  `model_not_allowed`: telling them apart would let a token enumerate the
  registry. A fallback policy does not turn the refusal into a substitution.
- **`get_project` came forward from wave E**, in its read-only part (record
  and grant, no limit yet): a client needs one call that says whether its
  token works and what it holds, and the cut-over checklist is built on it.
  The hint on `model_not_allowed` points at it until `request_change` exists.
- **The projects table has only the columns wave A uses.** `perimeter_only`,
  `limit_rub` and `alert_thresholds` arrive with waves B and D through the
  existing column migration, so no screen shows a field that does nothing.
- **Old rows are attached by `app` or by `client_id`.** agentish sent
  `app_url` on part of its calls only; its `X-Router-Client` label is on all
  of them (checked against the production log at the cut-over). The console's
  own rows (`channel = 'ui'`) are attached by the migration.
- **Not bounded by the grant:** a model an adapter picks for itself while
  serving a granted one (codex-oauth chooses the text model that leads an
  image request; Deepgram falls back to `nova-2` when the key may not use the
  model asked for, and now says so in the log). The row the project addressed
  is the granted one; the helper is the adapter's business. Stated here so it
  is a decision and not a gap.

An independent review of the change, before it was committed, found what the
design had missed. All of it is fixed in the same commit except the last item:

- **A file from a project could run in the operator's session.** Blobs
  rendered inline for any `image/*`, and SVG is an image that carries script: a
  token with no models at all could upload one, attach it to a run that fails,
  and wait for the operator to open it from «Картинки». The rule predates
  projects; projects made the uploader somebody else. Now only raster pictures
  and audio render, and every blob is served with a sandboxing
  `Content-Security-Policy`. Checked in a browser: the SVG downloads.
- **A parameter could name the model.** `claude-cli` passes `params.model` to
  the CLI, so the one granted row meant any model. Adapters now declare such
  parameters (`MODEL_PARAMS`) and the router refuses them for a project.
- **The installation showed through**: the name of a missing environment
  variable in an error's hint, the dry run's warnings, the task flags of
  `/capabilities`. All three are the operator's and are withheld from a
  project.
- **Of two granted providers of one id the first by name was taken**, retired
  or not. A live row now wins.
- **The console project's site and name could be edited and did nothing.**
  They are refused; the console's runs go out as the router itself.
- **Open: blobs have no owner.** Any caller holding a ref can read the file or
  attach it to its own run. Refs are random and nothing lists another
  project's, so this needs a leaked ref; closing it means recording who stored
  each blob, which is not done.
- **Left as is, on purpose:** `model_not_allowed` reaches the operator's
  notifications like any other failure (throttled by the usual cooldown). Right
  after the cut-over it is how an incomplete grant gets noticed;
  `NOTIFY_MUTE_CODES` silences it when it stops being news.

### Wave B as built (2026-11-28)

Where the code settled something this document left open, or went a step
aside from it:

- **Keys in `.env`.** `Settings` takes `extra="allow"` and a validator refuses
  every undeclared key that is not `PROVIDER_<ID>_API_KEY`: the strictness is
  what it was, with one family let through. A key is read once per process,
  from the environment and then from the file. A row created in the console
  answers at once when its key was already there or it needs none; a new key
  needs a restart, like every other secret.
- **One adapter dictionary.** `ProviderRows` (`router_mcp/providers.py`) owns
  the entries of row-defined providers in the same dictionary the router, the
  registry and the console read, and replaces an entry in place. The registry
  used to copy the dictionary; it now keeps the one it is given.
- **`catalog_scope` became a column** next to `perimeter`. The adapter class
  cannot say it: one class serves a market and a single server.
- **«Configured» without a key is true only inside.** Derived from the
  perimeter rather than from one more column.
- **The perimeter is a second set beside the grant**, not a property of it:
  `ModelRouter.fence()` returns the external provider ids for a
  `perimeter_only` caller and every place that asks «is this pair granted»
  asks «and is it inside» with it. Kept apart because the refusal has its own
  name and its own fix.
- **A gateway's `usage.cost` is `estimated`, never `provider`** (owner,
  2026-11-28), and only when the row has no confirmed price. `compute_cost`
  gained the flag; `RouterResponse.cost_is_estimate` carries it.
- **Thinking is switched off differently per server.** vLLM takes
  `chat_template_kwargs: {"enable_thinking": false}`. Ollama's `/v1` ignores
  `think: false` and takes `reasoning_effort: "none"`: measured on a 9B Qwen,
  203 completion tokens and 11 s with thinking, 4 tokens and under half a
  second without. Both live in the row's `default_params`.
- **A free row stays `computed` when the server reports cached tokens.**
  Ollama does; the guessed cache rate on top of zero made every run of an
  inside model read as an estimate of nothing.
- **Checked on the second installation (2026-11-28), as a service:** two
  BotHub models answered and were booked `estimated` with the gateway's own
  figure beside; an Ollama model answered, free and `computed`; a
  `perimeter_only` project holding one model on each side got
  `outside_perimeter` on the gateway, an answer from inside both pinned and
  unpinned, and saw only its inside row over REST and MCP. The refusal
  reached the operator by mail.
- **A mirrored catalog was the wrong default for an Ollama.** Its list holds
  embedding and OCR models as plain ids; each became a free chat row, and the
  dry run sent an unpinned chat to the embedding model (first by id among the
  free ones). Retiring the row does not hold under `full`: the sync follows
  the server. The connection was switched to `browse` and the row retired;
  the default for `internal` stays `full` (right for a vLLM serving one
  model), and the form now says when to choose the other.
- **Decided after the check (owner, 2026-11-28): a model retired by hand stays
  retired.** The console's retirement and the sweep mark the row
  `retired_by = 'operator'`; a sync skips it in every scope, and only the
  operator returns it («Вернуть в реестр», or adoption). Rows retired before
  this carry no mark and follow the old rule.
- **Not done:** the live check against a vLLM (needs its address on the
  installation); BotHub's `GET /images/models` schemas are not mapped, so its
  image models take the common `size` / `quality` / `n` and whatever a row's
  `extra_params` allows; embeddings and reranking stay out (owner: the local
  service uses them directly, the router is asked for chat only).
- **Section 8 went a step aside.** The second installation's LaunchDaemon,
  nginx server and install script were written into that host's private admin
  repository, not into `deploy/macos/` here: they name the host. What is
  generic (the pinned `mcp<2`, a hash check without GNU options) is here.

### Wave D as built (2026-12-02)

Where the code settled something this document left open, or went a step
aside from it:

- **A spent limit stops paid models, not the project.** Section 3 says the
  month's spend is compared with the limit before the provider is called, and
  section 6 says local models have no limit. Read together: once the limit is
  spent, a model that can cost money is refused (`limit_exceeded`), and a
  local row keeps answering, pinned or picked by the scan: served from an
  `internal` connection, zero rates with a confirmed origin, priced per
  request, no factor. The ladder ranges over those rows only. The other
  reading, refusing every request, is one condition away in
  `ModelRouter.plan`; the owner has not been asked which he meant.
- **The order of pricing.** A row's own factor first (`provider`): it is a
  statement line somebody read. Then a confirmed registry price. Then the
  connection's default factor (`estimated`): across two measured models it is
  off by 2.5 times. Then, for a dollar connection, wave B's rule; for a rouble
  one, `unpriced`.
- **`cost_usd` of a rouble run is derived**, `cost_rub / rate`, so the dollar
  reports stay whole; `cost_currency` says which figure is the provider's own.
  The reconciliation against `usage.cost` leaves rouble rows out: the two
  numbers are in different units there.
- **The month is the calendar month in UTC**, because `created_at` is. A
  boundary that moves with a setting was not built.
- **Nothing is backfilled.** Rows from before this wave have no `cost_rub`,
  including the rows of the month it is deployed in: a limit set that month
  counts from the deployment.
- **The first read of the rate does not hold the start.** It is the first turn
  of the timer. A host with no way out runs with `FX_SOURCE=off` and a typed
  rate. With no rate at all a dollar run has no rouble figure and does not
  count toward a limit; «Обзор» lists it as soon as a project has a limit or
  a connection prices in roubles.
- **A threshold is told once per period and per limit.** Raising a limit
  mid-month lets its shares be crossed again. A request that crosses two
  shares at once sends one message, for the higher.
- **The operator hears of a threshold, not of each refusal.** `limit_exceeded`
  is logged and kept out of the failure notices: a client that keeps calling
  would repeat it every cooldown until the month turns.
- **The first letters to somebody who is not the operator.** They go to the
  project's `contact_email`, an address the administrator approved with the
  project, through the same SMTP server; the host alone is enough, the
  operator's own list is not needed. The letter names the service and says
  nothing of where its console is.
- **An approval may carry the limit** (`limit_rub` on
  `POST /invites/{id}/approve`), so a project that comes in by invitation is
  bounded before its token can be collected. Not a field of the application.
- **A factor is the operator's, as a field.** The test of this wave found
  `/registry/models` handing it to a project token; it is left out there, in
  `/capabilities`, in the dry run and in a run's breakdown. The ratio of a
  run's rouble sum to the provider's own `usage.cost` is still there to be
  divided: both figures were a project's to read before factors, and hiding
  the provider's figure from it was judged a worse trade.
- **An independent review before the commit** found, and the same commit
  fixes: the factor in `cost.breakdown` and in the dry run's wording for a
  project token; a zero-priced row of an outside provider counted as free
  past a spent limit, though its adapter may name a sum that is booked (a
  CLI engine outside a subscription, a row on a subscription pool), which is
  why «free» became «local» above; a pinned id refused although the project
  held the same id as a local row; `FX_SOURCE` with an unknown word falling
  back to calling the bank; a dollar connection with a factor flagged as a
  mismatch on every row.
- **Not done:** reading BotHub's statement export back to derive factors and
  flag drift (section 4); factors beyond the two measured models (open
  question 1); reserving an estimate so that concurrent requests cannot
  overshoot together (accepted in «Consequences»).
- **Checked live on the second installation (2026-12-02, the day it was
  deployed there):** the Central Bank's feed is read by the service itself;
  BotHub runs on gpt-4.1-mini and deepseek-chat are booked in roubles as
  `usage.cost` times the row's factor, `cost_source = 'provider'`; a trial
  project with a limit of 0.02 RUB got the letters at 80 and 100 per cent
  (the mail server accepted both and both operator notices), then
  `limit_exceeded` with HTTP 402 on a factored BotHub row and on one with no
  factor, while its local row went on answering, pinned or not; the project's
  token saw no factor and no currency of a connection.
- **Not checked live:** whether the letters reached the mailbox. The log rows
  were held against the statement on 2026-12-22, next section.

### Wave E as built (2026-12-23)

- **A fifth tool, `withdraw_request`.** Section 1 lists the state `withdrawn`
  and section 7 gave no way into it.
- **One request, one matter.** Models, a limit or words. A request that asks
  for both a model and money could only be half approved.
- **An unknown model name is accepted from a project** and marked for the
  operator, for the reason `model_not_allowed` does not tell unknown from
  ungranted. Approval refuses it: «одобрена» must mean the model answers.
- **A request in words may be approved with a model.** «Нужна модель для
  картинок» is the usual question, and the operator picks the answer.
- **Applying is a difference, not a replacement**, so a request that was open
  for a week does not undo what was granted in between.
- **Letters to an applicant go only on the administrator's act.** Section 7a
  kept the service from writing to strangers; an application's address is
  typed by the holder of the link and proven by nobody, so submitting sends
  nothing. The token collected at a link is not announced either: its holder
  is the one reading.
- **The invitation is shown as the first entry of a project's history** on
  the card, by reference; its thread stays on «Приглашения».

### Wave F as built (2026-12-23)

- **`load_probe` is `none` or `vllm`.** Section 4 also listed `ollama`, and
  section 5 says why it would do nothing: Ollama publishes no queue.
- **The probe is asked while holding a slot**, so at most `max_concurrency`
  requests poll a server, and the line behind them keeps its order.
- **The probe fails open.** It is a courtesy to the owner; a metrics page that
  is down must not take the models down too.
- **The gauge counts the router's own requests as well.** vLLM does not say
  whose they are. With the cap below the server's parallelism, as section 5
  asks, the router's requests do not wait there.
- **`provider_busy` steps over the provider, not the model**, in the fallback
  ladder: the line is the server's.
- **The row's priority overrides the caller's**, or a project could put itself
  ahead of the owner through `extra_params`.
- **Editing the four settings keeps the adapter.** Rebuilding it closes the
  client under the requests it is serving, and a cap is tightened exactly when
  the server is loaded.
- Built-in providers have a line too, with no cap and no field to set one.

### BotHub's statement, second reading (2026-12-22)

The statement of 2026-11-26 to 2026-12-22 (33 lines) against the log, plus
live requests that returned the debit itself:

- **The booking is right.** Seven factored rows (24–30): 0.03158 RUB booked,
  0.0316 RUB in the statement. Every line but one from the router matched an
  answered log row by time, model and tokens, and no answered row was missing.
  The other is row 50, `response_truncated`: debited (0.0019 RUB), logged with
  no tokens and no cost.
- **A cap is 216 RUB per million**, the corporate rate BotHub publishes; the
  rounding in the statement allows 215.96 to 216.02. The site's price list
  filtered to private clients on ELITE is lower by about 1.38 times and does
  not describe this account.
- **What a multiplier is made of.** One base per upstream dollar, times a
  discount of the model: deepseek-chat 1, deepseek-v4.1-flash 0.76, glm-5.3
  0.75, gpt-4.1-mini 0.4. The 0.76 is the site's «-24%», shown in the mode ECO
  only. How the mode is chosen is not in the public documentation.
- **It drifts.** The base went from 701 531 caps per dollar (11-26) to about
  709 300 (12-22), and glm-5.3's discount changed around 12-01.
- **`usage.cost` is not guaranteed.** glm-5.3 carried it until 12-01 and not
  from 12-21, so a factor has nothing to multiply; the row has token prices in
  roubles instead (160.82 and 505.4 per million; no cache rate measured).
- **The debit is in the answer when asked for.** `"bothub": {"include_usage":
  true}` in the request body adds `usage.bothub.caps`, a whole number rounded
  up, on every one of the four models, glm-5.3 included, in a stream as well.
- **Decided (owner, 2026-12-22): book the debit from caps.** The connection
  carries `caps_price`, the price of a million caps (216). With it the adapter
  asks for the debit in every chat request and the run is booked as caps ×
  price, ahead of factors and typed prices, which stay as the fallback for an
  answer without caps. Off by default: the field is BotHub's own extension and
  another server may refuse a key it does not know. Images are covered since
  2026-12-23: BotHub names the debit for a generation and for an edit.
- **A failed run that was charged is booked** (owner, the same day). An answer
  that is metered and unusable (`response_truncated`, `content_filter`,
  `empty_response`) keeps its tokens and cost on the error row and counts
  against the limit. The same holds for OpenRouter (the sum it names in
  `usage.cost`, since it does not charge for every empty answer), DeepSeek and
  Claude API (by tokens; a Claude refusal before any output only in the
  categories Anthropic bills). A stream cut in the middle has no closing usage
  and stays `cost_unknown`.

## Consequences

- Every call is attributable to a record that can be granted, limited and
  written to. `request_logs.app` stops being the identity and becomes history.
- agentish must start sending a credential it never sent; posinus and
  librarian change one environment variable. All three should read
  `model_not_allowed` and `limit_exceeded` as "ask the operator", not as an
  outage.
- Unhinted requests change behaviour: selection ranges over the project's
  grant, so "the cheapest model in the registry" becomes "the cheapest model
  this project may use". A project with one granted model per task gets a
  fixed route without pinning anything.
- The limit is checked before the call and booked after it; concurrent
  requests can pass together. Accepted: the alternative is reserving an
  estimate per request, which the dry-run arithmetic cannot give for images
  and audio.
- A rented server's month is only known when it ends, so a project's rent
  figure moves all month and is final after the close.
- Two currencies and a rate table enter accounting. A day with no rate uses
  the last known one and says so (`cost_source` stays as computed; the row
  carries the rate's date).
- Tokens travel in a header, so every installation needs TLS in front of the
  router. The new one will have it (owner, 2026-11-26).

**2026-12-22, after a spent limit.** The owner confirmed that whatever moves no
money keeps answering, and added subscriptions to local models. Which provider
runs on one is the adapter's word, not the registry's: a subscription row looks
like any row nobody priced, and a missing price alone must not open a way past
the limit. A price or a factor typed on the row outranks the adapter.

## Open questions

1. **BotHub's factors beyond four text models.** Measured: gpt-4.1-mini,
   deepseek-chat, deepseek-v4.1-flash, glm-5.3 («BotHub's statement, second
   reading»). Not known: whether image and audio requests follow `usage.cost`
   at all, and whether it doubles in DeepSeek's peak hours («в пик ×2» on the
   site). Each granted model gets its factor from a statement line, or from
   `usage.bothub.caps`, before it is relied on for a limit.
2. **vLLM's per-request `priority` field**: answered on 2026-12-23. vLLM's
   documentation has it on chat completions («lower means earlier handling;
   default: 0») and says that a value other than 0 is an error unless the
   server runs `--scheduling-policy priority`. Still to be tried live. The local servers are
   vLLM (owner's documentation for one, the second expected to match); the
   field is to be tried on one of them once its owner agrees to the flag.
3. **`router_share`**: answered on 2026-12-23, a fraction typed by the operator,
   the whole by default. The question was: who decides which part of a server's rent belongs to
   the router's traffic when most of its work is its own: a fixed fraction
   typed by the operator (assumed here), or measured from the server's own
   counters.
4. **Allocation basis**: `tokens` by default, chosen per payment. ChatGPT is
   better divided by `seconds`, since its pictures report no tokens.
   `notional_cost` was dropped: only the CLI engines report one.
5. **The mail server and backups of `data/router.db`** on the new
   installation (the log is the only record of spend) — the owner decides
   later. TLS is settled: it will be terminated in front of the router.
6. **Embeddings and reranking.** The router has neither task. The local
   servers run an embedding and a reranking model for their own product and do
   not publish them to the network; BotHub lists embedding models. Whether
   projects need either through the router is not decided.
7. **Priority between projects** inside the router's own queue is not
   designed: the queue is first come, first served.

## Alternatives considered

- **A separate branch or a `corp` mode flag** — rejected by the owner: the
  router is one product. A mode flag would also leave the personal
  installation on the path nobody tests.
- **Keeping `AUTH_TOKEN` as the token of a built-in unrestricted project**
  (the agent's first proposal, a soft migration) — rejected by the owner: a
  short outage is cheaper than a second way in that has to be remembered and
  later removed.
- **A grant by provider or by tier instead of by pair** — a provider that
  lists four hundred models makes "allowed: openrouter" mean nothing, and a
  tier is a price class, not a decision about data.
- **Perimeter as a property of the model list alone** — a list is typed by
  hand; one wrong row sends inside data outside. A flag on the provider and a
  flag on the project make that an error the router refuses.
- **Per-request amortisation of rent** (`monthly_cost / quota × units`, the
  existing hook) — needs a quota nobody knows for a rented GPU server, and
  charges the first project of the month the same as if the server were full.
- **Storing provider keys in the database with the row** — the console would
  become a place where secrets are read. Keys stay in the environment, named
  by the row.
- **Limits in the provider's currency** — a project with both a dollar and a
  rouble provider would have two limits and no total.
