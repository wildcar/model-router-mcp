# model-router-mcp — functional & technical specification

Source of truth for *what the product does* and *how it is built*. Keep in sync
with reality (update before code when the contract changes).

## Purpose

An MCP server that routes a request to an appropriate AI model and returns the
response, across multiple *tasks* (text-to-text, image-to-text, text-to-image,
image-to-image, speech-to-text, text-to-speech, text-to-audio, text-to-video,
image-to-video, cli) and multiple providers. It maintains a registry of known/connected models
(service-provider → model-provider → model) with cost tiers, logs every request
and response keyed by an *external* user id (users are managed elsewhere; only the
id arrives, for per-user statistics), and computes per-request cost from registry
prices (with a hook for monthly-subscription amortization). Besides HTTP/API
providers it can invoke `claude`/`codex` via CLI. A web console allows testing the
service and administering the registry.

## Stack

- Python 3.11+ (developed/tested on 3.12).
- MCP: official `mcp` SDK (FastMCP) over **Streamable HTTP**.
- Web/server: FastAPI + uvicorn; Jinja2 templates + vanilla JS for the UI.
- HTTP client: httpx (async). Config: pydantic-settings. Storage: aiosqlite (raw SQL).
- Deployment target: a single long-running ASGI process.

## Architecture

```
MCP client ─┐                         ┌─ adapters/* (one per provider):
            ├─→ FastAPI app ──────────┤    openrouter (chat+image), deepseek &
Web browser ┘   ├─ /mcp  (FastMCP …)  │    claude_api (chat), codex_oauth (text/vision/image),
                │                     │    replicate (many tasks, async),
                │                     │    deepgram (stt), elevenlabs & yandex (tts),
                │                     └    codex_cli & claude_cli (cli)
                ├─ /api/v1/* (JSON API; also mounted at /api for old pages)
                ├─ /, /overview, /models, /logs, /connections (Jinja2 frames)
                └─ /blobs/{ref} (binary payload serving)
                         │
                         ▼
              ModelRouter.dispatch ──→ RegistryService (catalog+manual merge)
                         │              accounting.compute_cost
                         ▼
                  Database (aiosqlite): service_providers, registry_models,
                  subscriptions, request_logs   +   BlobStore (disk)
```

The `domain/` package holds pure types (Modality, RouterRequest/Response, Usage,
Attachment, errors). Adapters, routing, accounting, mcp and web all depend inward
on it; adapters never touch storage/mcp directly.

## Functional requirements

1. ✅ Normalized provider-adapter interface (`generate(request, model)`), task-aware.
2. ✅ Model registry with 3-level mapping, cost tiers (free/cheap/expensive), manual + catalog rows.
3. ✅ OpenRouter live catalog merge into the registry (TTL-cached).
4. ✅ Routing: explicit `model_id`, or task + tier/provider hints, or a per-billing-group default. A configured `DEFAULT_*_MODEL` outranks the price scan when the request carries no hints at all (any hint returns the request to the scan; a default that cannot do the task is ignored).
5. ✅ Per-request/response logging by `external_user_id` with token usage and cost.
6. ✅ Cost computation from registry prices; amortized-subscription hook (table + field).
7. ✅ MCP tools over Streamable HTTP: `list_models`, `chat`, `decide`, `generate_image`, `edit_image`, `transcribe`, `synthesize_speech`, `run_cli`, `get_usage`.
8. ✅ Web UI: test console (chat/image/stt/tts) + registry admin (providers: `enabled` admin toggle + live `configured` state, manual models) + logs/usage.
9. ✅ Modality breadth: image (Codex OAuth), STT (Deepgram), TTS (ElevenLabs). [Phase 2]
10. ✅ Direct adapters: DeepSeek (OpenAI-compatible), Claude API (Anthropic Messages). [Phase 3]
11. ✅ CLI engines: `codex` (`codex exec --json`) and `claude` (`claude -p --output-format json`), via `run_cli` with a cwd whitelist and a configurable default cwd (`CLI_DEFAULT_CWD`). [Phase 4]
12. ⏳ Full billing reports / amortization rollups. [later]
13. ✅ Production deploy: systemd unit (auto-restart), nginx+TLS, `/health`, `/mcp` Bearer auth, manual `deploy.sh`.
14. ✅ Truncation is a distinct, self-explaining failure (`ResponseTruncated`), never "empty response"; `finish_reason` is logged.
15. ✅ Per-provider catalog sync on a period: adapters expose `list_catalog()`, models missing upstream are deprecated rather than deleted, seeds never resurrect a retired id.
16. ✅ Price provenance per model (`price_source`, `price_source_kind`, `price_checked_at`) and per provider (`pricing_url`); unverified prices surface as `cost_source='estimated'`.
17. ✅ Request-level fallback policy for dead/unavailable models (`same` / `cheaper` / `pricier`), with the substitution reported and logged.
18. ✅ Web contract: `/api/v1`, the `Run` envelope, the typed error envelope, `{items, total, next_cursor, facets}` lists, cursor-paged and column-projected log. [console wave 0]
19. ✅ Call provenance and execution detail in the log: channel/tool/client, HTTP retries, upstream status and request id, token breakdown (cache/reasoning), `finished_at`.
20. ✅ Response files are served safely: MIME whitelist for inline rendering, `nosniff`, immutable cache, byte ranges.
21. ✅ Capabilities: the parameter matrix is derived from adapters (`SUPPORTED_PARAMS`), served with the glossary and the server-fixed settings. [console wave 1]
22. ✅ Dry run: `POST /api/v1/plan` explains what would happen without touching the network, and answers even when nothing can run.
23. ✅ Console screens: five-item navigation, the «Прогон» form built from capabilities, one inspector with a two-level timeline over the `Run` envelope, partial price editing with provenance-based protection.
24. ✅ Accounting tells a missing rate from a zero: `unpriced`, per-character TTS, cache/reasoning tokens at their own rates, notional subscription money kept apart. [console wave 2]
25. ✅ Spend with groupings and a price-source split; the total is labelled a lower bound whenever it cannot be complete.
26. ✅ Closed health summary, live provider key probes, MCP tool inventory with call statistics.
27. ✅ Runs have identity and a lifecycle: submitted, polled, cancellable, idempotent by `client_request_id`, grouped by `batch_id`; the log row exists from the start and a restart closes it as `interrupted`. [console wave 3]
28. ✅ CLI output is read line by line and reported as it arrives; cancelling a run kills the process.
29. ✅ Retention: configurable lifetimes for log rows and response files, a preview, a purge and an orphan sweep. Unset means keep forever, which is the previous behaviour.
30. ✅ Tasks and media are two declared axes; `Modality` is the billing/endpoint group. A model declares the set of tasks it supports, so "produces images but cannot edit one" is expressible. [ADR-0006]
31. ✅ Asynchronous providers: a prediction is created, polled, cancellable upstream, and its result is fetched into the blob store before the provider's link expires. Billing per second of provider compute is its own unit and its own rate. [ADR-0007]
32. ✅ Replicate as a provider: the catalog is an env-configured allowlist, inputs are mapped through each model's own OpenAPI schema, prices arrive `unknown` and are typed in by hand.
33. ✅ A stored file can be handed to a provider by a signed, expiring link on a separate host; without a signing key nothing is served on that path.
34. ✅ A provider's model list can be asked for on demand and stored selectively: the registry keeps the models that answered a request (`confirmed_at`), what a human curated, and nothing else. A market-sized catalog is browsed, not mirrored. [ADR-0008]
35. ✅ A price may depend on the time of day: a row carries its base rate plus the UTC windows in which every rate is multiplied (`price_schedule`), and cost, the dry run and the fallback ladder all read the rate in force at that moment. DeepSeek's peak hours are the first case.
36. ✅ Application identity (`app_url` / `app_name`): the site the app runs on wins, a plain name is the fallback, and the effective identity is logged, filterable in the journal and forwarded to providers that have such a parameter (OpenRouter's `HTTP-Referer` / `X-Title`). A request with no identity is made as the router itself: `https://mr.wildcar.org` (`SELF_APP_URL`). Since 42 the two are fields of the project, not of the request.
37. ✅ OpenRouter's dedicated images endpoint (`POST /images`): rows marked with the `images_api` capability — models absent from `GET /models` entirely, meta/muse-image first — generate and edit images there (`input_references` for reference photos), and an unmarked row follows the chat endpoint's own «use /api/v1/images» 404 instead of dying on it. The adapter now declares `image-to-image`.
38. ✅ A provider whose models are computed in this process (`local`): an adapter that calls a Python function instead of an endpoint and is otherwise indistinguishable — the same `runs`, the same error envelope, a `usage` row at exactly zero. Inference runs in a thread pool behind a semaphore (`LOCAL_MAX_CONCURRENCY`), under a deadline (`timeout`, retriable); missing weights are `model_not_loaded`. First model: UVDoc, straightening a photographed page (`local/uvdoc`). [ADR-0009]
40. ✅ Decision models (`text-to-decisions`): typed questions about a text — `noul` (yes/no), `choice` (one of N), `score` (an ordered scale) — answered with probabilities on OpenRouter's `POST /systemone` (the same call as `/api/alpha/decisions`). First model: TypeSafe Jev (`typesafe/jev-1.13`, alias `~typesafe/jev-latest`), absent from `GET /models` like GPT Image, rows typed in. Billed as `chat`: input tokens at the registry rate, output free. MCP tool `decide`, HTTP `POST /api/v1/decide`, the same shorthand on `/runs`.
41. ✅ The console signs in on its own page (`/login`, session cookie) instead of nginx's HTTP Basic dialog, which password managers filled unreliably; users stay in the same htpasswd file (`WEB_AUTH_HTPASSWD`). See «Console login».
42. ✅ A project is the caller: a record with its own token(s), the model pairs granted to it and a contact address; every client call on `/mcp` and `/api/v1` carries the project's Bearer token, and the shared `AUTH_TOKEN` and the loopback exemption are gone. [ADR-0011, wave A]
43. ✅ A project's grant bounds everything: a pinned pair, automatic selection, the fallback ladder and every list a project can read. [wave A]
44. ✅ Providers as rows: a generic OpenAI-compatible adapter instantiated per `service_providers` row (local servers, BotHub), each marked `internal` or `external`; a `perimeter_only` project never reaches an external one; a registry row may carry `default_params`. See «Providers as rows and the perimeter». Checked live against an Ollama and a hosted gateway (BotHub); a vLLM is still to be checked live, and a gateway's image-model schemas are not mapped. [wave B]
45. ⏳ A second installation on macOS (launchd), from the same code. [wave C]
46. ✅ Limits in roubles: a provider prices in its own currency (`USD` or `RUB`), a gateway's reported sum is turned into its real debit by a per-model `cost_factor`, every priced log row carries `cost_rub` at the Central Bank's rate of the day, a project may have a monthly `limit_rub`, and a threshold crossed sends one letter. See «Roubles and the monthly limit». [wave D]
47. ✅ Requests: a project asks for models or a limit through its token, the operator approves, edits or rejects in the console, and both sides have one thread. Applicants and projects are written to by mail. See «Requests and letters (47)». [wave E]
48. ✅ The owner of a shared server goes first: a per-provider cap and queue in the router, a load probe, a priority value where the server takes one. See «The owner of a server goes first (48)». Not checked on a live vLLM yet. [wave F]
49. ✅ Monthly rent of a server or a subscription is spread over the projects that used it, at the month's close, and never counted against a limit. See «Rent (49)». [wave G]
50. ✅ The service says how it is called before anyone is signed in: `GET /llms.txt`, a `WWW-Authenticate: Bearer` challenge and a `hint` on every 401, a JSON 404 under `/.well-known/`, and a line on the login page. See «What a caller without credentials is told».
51. ✅ A new project comes in by invitation and by nothing else: the administrator issues a one-time link, its holder (a person on a page or an agent over JSON) fills in an application, asks questions in a thread and, once the administrator approves, collects the project's token at the same link, once. Both sides are plain HTTP calls, so a model can work either. See «Invitations». [ADR-0011, §7a]
52. ✅ A caller without access is bounded before any token is checked: per client address the nginx template limits requests (`/mcp` and the API; the sign-in page and invitation links separately) and connections, and the application counts unknown tokens and stops looking them up, while a live token from the same address still passes. See «Who is calling» and «Deployment».
53. ✅ The service is updated from the console: «Обзор» shows the commit that runs, asks the repository what is new, and one button moves the installation to the head of its branch — fetched, fast-forwarded, import-checked, restarted, and put back if it does not answer `/health`. The work is done by a separate process, never by the web process itself. See «Update from the console (53)».
54. ✅ An OpenAI-compatible API on `/v1`: `GET /v1/models` and `POST /v1/chat/completions`, with `stream`, `tools` and `response_format`, behind the same project token, grant, limit and journal. A client written for OpenAI changes its base URL and key. Streaming and function calls are real on `openai-compat` connections; the built-in adapters answer text, whole. See «The OpenAI-compatible API (54)». [ADR-0013]
55. ✅ Embeddings: the task `text-to-embeddings` on `openai-compat` connections and `POST /v1/embeddings` in OpenAI's shape, behind the same token, grant, limit, queue and journal. The model is always the one the caller named. See «Embeddings (55)». [ADR-0013]
55. ✅ A project's contact may get a summary by mail, daily or weekly: requests, failures, tokens and roubles by model for the last finished period. Off unless the operator turns it on. See «Summary letters (55)».
56. ✅ Pictures on `/v1`: `POST /v1/images/generations` and `POST /v1/images/edits` in OpenAI's shape, over the tasks `text-to-image` and `image-to-image` of any connection. See «Pictures on /v1 (56)». [ADR-0013]
57. ✅ Three perimeters instead of two: `internal`, `national`, `foreign`; a project names
   the widest one its data may reach. See «Providers as rows and the perimeter (44)».
59. ✅ What an agent met on its way in: an invitation can be waited on (`?wait`), a project
   replaces its own token, and `/project` says what the journal keeps, how much text a
   model takes and how many requests its server takes at once. See «Invitations (51)» and
   «A project replaces its token (59)».
60. ✅ The console has a light theme and draws tasks as icons; no field or table leaves its
   card, long explanations are cut to a line. See «Screens».

## Tasks, media and billing groups (30)

Contract for requirement 30. Reasoning and rejected alternatives: `docs/adr/0006-task-and-media-axes.md`.

**`Media`** — what a payload is: `text`, `image`, `audio`, `video`, `file`. Types a
task; never routes. `file` never appears in a signature's `requires`.

**`Task`** — the operation asked for, in HuggingFace `pipeline_tag` wording. Each
task has a static signature (`requires` / `optional` / `produces` sets of media)
and belongs to exactly one billing group:

| Task | requires | optional | produces | group |
|---|---|---|---|---|
| `text-to-text` | text | | text | `chat` |
| `image-to-text` | image | text | text | `chat` |
| `text-to-image` | text | | image | `image` |
| `image-to-image` | image | text | image | `image` |
| `speech-to-text` | audio | text | text | `stt` |
| `text-to-speech` | text | | audio | `tts` |
| `text-to-audio` | text | | audio | `audio` |
| `text-to-video` | text | | video | `video` |
| `image-to-video` | image | text | video | `video` |
| `text-to-decisions` | text | | text | `chat` |
| `text-to-embeddings` | text | | text (vectors) | `chat` |
| `cli` | text | | text | `cli` |

`domain/task.py` owns the table. `validate_task_inputs()` is the single check that
a request carries what its task needs, and it names the missing medium.

The instruction is optional for `image-to-image` because background removers and
upscalers take a picture and nothing else. A model with no prompt-like property
receiving text the task only *offered* reports it in `ignored_params` and runs;
one whose task **requires** text still refuses, because a generator with nowhere
to put a prompt cannot produce what was asked for.

### Attachment roles

A signature says what media a task needs, never how many of each or as what. Two
images with different meanings — a person and a garment, a picture and a mask, a
target and a face — are told apart by `Attachment.role`, out of the closed
vocabulary in `domain/messages.ATTACHMENT_ROLES`: `image`, `mask`, `face`,
`garment`, `reference`, `style`. `POST /api/v1/runs` takes it per attachment
(`attachments[].role`); an unknown role is a 400 with the vocabulary in it.

A role binds to the model's own input property through the registry row's
`input_map` (`{"image": "human_img", "garment": "garm_img"}`), which only a human
can write: a schema publishes `human_img` and `garm_img` and never says which is
which. Falling back, the adapter tries the role as a property name and then a
narrow per-role guess table; a role it cannot resolve is an error naming the
model's real inputs, never a positional guess. An attachment with no role binds
positionally, exactly as before roles existed. Roles bind first, so a positional
attachment cannot take the property a named one was headed for. Every role is
delivered through the same file path as the primary image, so a mask above
`DATA_URI_LIMIT` travels as a signed `PUBLIC_BLOB_BASE_URL` link. The role is
kept in the request snapshot and shown in the log inspector.

«Прогон» draws one row per chosen file — the name and a role — but only when
more than one file is chosen and the task takes an image: a single file is the
obvious one and binds positionally, and six selects on a text prompt are noise.
The roles offered are the keys of the pinned model's `input_map`
(`GET /api/v1/registry/tree` carries them on the variant), falling back to the
whole vocabulary when nothing is pinned. The first file is preselected as
`image`, which is the subject in every one of these models, and the guess is
visible rather than implied. The words come from `web/labels.ATTACHMENT_ROLES`,
which `tests/test_capabilities.py` pins to the domain vocabulary — a label for a
role the API rejects is a form that cannot be submitted.

**`Modality`** is the billing group and the endpoint name. Tasks outnumber groups
because `text-to-image` and `image-to-image` bill identically. `accounting/`
takes only `Modality`; callers pass `task.billing_group`. That is why log rows
written before tasks existed price exactly as they did.

Declarations: `RegistryModel.tasks` (stored in `registry_models.tasks`, comma
joined), `ProviderAdapter.supported_tasks`, `SUPPORTED_PARAMS` keyed by task.
`supported_modalities` is a derived read-only view. A request carries `task`;
`modality` is still accepted on the API and MCP and maps through `Task.from_str`,
where `chat` means `text-to-text`, `image` means `text-to-image` (the old
`generate_image` had no way to send an input image), `stt`/`tts`/`cli` map to
their obvious task. `request_logs` stores both `task` and `modality`.

## Asynchronous providers and compute billing (31–33)

Contract for 31–33. Reasoning: `docs/adr/0007-asynchronous-provider-predictions.md`.

A prediction is created with `Prefer: wait` and `Cancel-After`, and the create
call is **never retried** except on 429 — a retried create bills twice. Polling
backs off from 1 s to 10 s; timeline steps follow a coarser ladder so a long run
cannot exhaust the 500-step cap. Cancelling a run cancels it upstream, because
the provider charges by the second until told to stop.

Results are downloaded into the blob store by a client carrying no credentials
(the files are on another host). Bounded by `REPLICATE_MAX_OUTPUT_MB` and by
count; anything larger stays a link and the run still succeeds.

**Per second of provider compute** is a billing unit of its own:
`Usage.compute_seconds` metered from the provider's own figure, priced by
`RegistryModel.compute_price_per_second`, in the `audio` and `video` billing
groups. Never `audio_price_per_second`, which counts seconds of a file.

Replicate rows arrive `price_source_kind='unknown'` and `tier='expensive'`, so
they stay out of automatic selection until a rate is entered by hand, and a run
that consumes compute with no rate is `unpriced`.

`GET /public/blobs/{ref}?exp&sig` is the only route outside the auth gate: an
HMAC over the ref and the deadline, on a separate host
(`PUBLIC_BLOB_BASE_URL`), so a provider that takes file inputs by URL can fetch
one file for a few minutes. It answers `HEAD` as well as `GET`, under the same
signature check: Replicate's gateway probes an input link first. No
`PUBLIC_BLOB_SIGNING_KEY`, no service at all.

## Catalog freshness, price provenance, fallback

Contract for requirements 14–17.

### Failure taxonomy (14)

`ResponseTruncated(ProviderError)` is raised when a provider returns no usable
content *and* reports that generation hit the output-token ceiling
(`finish_reason == "length"` / `stop_reason == "max_tokens"`). The message names
the ceiling and the tokens actually produced, so the caller knows to raise
`max_tokens` instead of debugging the prompt. `request_logs.finish_reason` keeps
the provider's stop reason for both successful and failed calls.

`ContentFiltered(ProviderError)` — code `content_filter`, 422, not retriable —
is the provider's safety filter refusing the input or withholding the output.
`InsufficientCredits(ProviderError)` — code `insufficient_credits`, 402 — is an
empty provider account, which only an operator can fix. Both are recognised in
one place, `adapters/base.provider_error_for(message, provider_status)`: HTTP
402 is credits outright, the rest is matched on the provider's own wording
(`CONTENT_FILTER_RE`, `NO_CREDITS_RE`; the sentences come from this log —
Replicate «flagged as sensitive» / E005 / «NSFW content», OpenRouter «filtered
due to the prompt triggering our content management policy» and «Insufficient
credits», DeepSeek «Insufficient Balance»). The retry mixin classifies every
4xx through it and reads a 403 body before calling it a bad key; OpenRouter's
`finish_reason=content_filter` and Anthropic's `stop_reason=refusal` on an
empty answer raise `ContentFiltered` directly. Every failed row carries the
code in `request_logs.error_code` (null on rows written before the column),
and the run envelope's `error.code` is read from it.

### Catalog sync (15)

- `ProviderAdapter.list_catalog()` returns `list[RegistryModel] | None`; `None`
  means "this provider has no queryable catalog" (CLI engines, TTS/STT).
- `RegistryService.sync_provider(provider_id)` / `sync_all()` reconcile one or all
  providers; both are TTL-guarded (`MODEL_CACHE_TTL_SECONDS`) and force-able.
  A background task in the app lifespan re-syncs every
  `CATALOG_SYNC_INTERVAL_SECONDS` (0 disables); `POST /api/registry/refresh`
  triggers it by hand.
- Reconciliation rules:
  - seen upstream → `last_seen_at = now`, `is_active = 1`, `deprecated_at = NULL`;
  - absent upstream → `is_active = 0`, `deprecated_at = now`. Rows are never
    deleted: logs and cost history reference them. Rows with `source = 'manual'`
    are exempt: an allowlist-shaped catalog (Replicate's `REPLICATE_MODELS`)
    lists what is allowlisted, not what the provider serves, so "absent" there
    says nothing about the operator's row — curation is withdrawn by hand;
  - prices from a catalog that carries pricing (OpenRouter) overwrite rows whose
    `source = 'catalog'`; rows with `source = 'manual'` keep their prices,
    display name and pricing mode;
  - a catalog without pricing (DeepSeek, Anthropic) never zeroes an existing price.
- Bootstrap seeds are insert-if-absent, so a retired model id cannot be
  resurrected by a restart.

### Asking a provider, and keeping only what answered (34)

Contract for requirement 34. Reasoning and rejected alternatives:
`docs/adr/0008-catalogs-are-asked-registry-keeps-what-answered.md`.

- `ProviderAdapter.catalog_scope` — `full` (mirror the catalog, the default) or
  `browse` (refresh *active* rows only: no inserts, and no re-activating a row a
  sweep retired — in a market that lists everything always, "seen upstream" says
  nothing, and the way back is adoption). OpenRouter is `browse`: it lists 424
  ids of which five were ever addressed here, and every mirrored row joined the
  pool automatic selection sorts by price. `SyncReport.offered` counts what was
  left out.
- `registry_models.confirmed_at` — when a request to that exact pair came back
  with an answer. Set once and never moved, written only by
  `confirm_registry_model` (a catalog sync cannot touch it), no revision bump,
  and a failed attempt confirms nothing. Backfilled from the log on migration.
- `GET /api/v1/registry/catalog/{provider}` — the live list, stored nowhere, each
  entry flagged `known` / `active` / `confirmed_at`. 503 when the provider has no
  credentials; `has_catalog: false` when it has no catalog endpoint at all.
- `POST /api/v1/registry/catalog/{provider}/adopt` — writes named rows from the
  provider's own answer. An adopted row is unconfirmed until something answers.
- `POST /api/v1/registry/catalog/{provider}/prune?dry_run=` — retires active rows
  that nothing confirmed (as the operator: `retired_by = 'operator'`, so a
  mirrored catalog does not bring them back either). Kept: confirmed, `source` of `manual`/`seed`, a price a
  human vouched for, or a model_id the log mentions at all. Rows *already*
  retired that none of those four reasons protects are deleted outright
  (reported as `deleted`): «не удаляем — на строку ссылаются» is vacuous for a
  row nothing references, and such rows only clutter the «снятые» filter.
- codex-oauth has a catalog: `GET {CODEX_BASE_URL}/models?client_version=` lists
  the account's text models with their context window, input media and their own
  reasoning levels. It hides models that ask for a newer client, so
  `CODEX_CLIENT_VERSION` defaults to `999.0.0`; `visibility: hide` and
  `supported_in_api: false` entries are skipped, and the image tool model is
  appended because it is addressable but not listed. Rows are priced `unknown`:
  a subscription publishes no rate, and a zero would win every automatic pick.
- `CODEX_PROXY_URL` sends codex-oauth, and only it, through an HTTP proxy: the
  catalog, `/responses` and the token refresh. Empty means the same way out as
  every other provider. The CLI engines do not read it. Concurrent requests
  that meet an expired access token refresh it once: the refresh token is
  single-use.
- A refusal retires a row (ADR-0010). codex-oauth reads `/responses` answering
  HTTP 404 `model_not_found` or HTTP 400 «model is not supported» as "this slug
  is gone": the request fails with `model_unavailable` naming the slug (a
  fallback policy may act on it), and the row is retired at once with
  `retired_by: "backend"` — not left to a catalog sync, because on 2026-09-08
  `GET /models` kept listing gpt-5.5 for hours after `/responses` stopped
  serving it. A row retired that way stays retired through catalog syncs for
  24 h (`held` in the sync report); afterwards the catalog is believed again.
  The console's restore clears the mark.
- `catalog_rank` is the model's place in its provider's own catalog, 1 first
  (ADR-0014; codex-oauth's `priority`, null elsewhere). A request that names the
  provider and no model goes to the best rank among rows equal by tier and
  price; without a named provider the rank takes no part. It is in
  `list_models` and the registry API.
- The text model that leads a codex-oauth image request comes from the
  registry: the first active `text-to-text` row by `catalog_rank`, unranked ones
  after, confirmed first. `CODEX_IMAGE_MAIN_MODEL` (empty by default) goes ahead
  of them while its own row is active. When the leader is refused mid-request the image call is repeated once
  with the next live leader (the first call drew nothing, `usage` empty); the
  run then carries `requested_model_id` = the image model and a
  `fallback_reason` naming both leaders, and the timeline gets a `fallback`
  step. With no live leader left the error's `hint` names the retired slugs and
  says to refresh the catalog.
- The backend ignores the `image_generation` tool's `model`, `size` and
  `quality` (2026-09-10: `gpt-image-2.5-flare`, `gpt-image-2.5` and a made-up
  slug all drew, and `response.completed` echoed `gpt-image-2-codex` / `auto` /
  `auto` each time; the leading model picks size and quality when it calls the
  tool). `CODEX_IMAGE_TOOL_MODEL` therefore names the log row, not the drawing
  model. The adapter reads the stream to `response.completed` and logs what was
  applied in `usage_raw` — `backend_image_model`, `actual_size`,
  `actual_quality` — next to the requested `size` / `quality` / `main_model`.
- Per-model parameter options: levels a catalog publishes are stored as
  capabilities (`effort:xhigh`) and served on the tree node as `param_options`.
  A pinned model narrows the «Глубина рассуждения» select to its own levels; with
  no model pinned the form offers the union the backends accept.

### Price provenance (16)

`registry_models` gains `price_source` (URL or `api:<endpoint>`),
`price_source_kind` (`api` | `page` | `manual` | `estimate`) and
`price_checked_at`; `service_providers` gains `pricing_url`. Where a provider
publishes prices through its API (OpenRouter `/models`) the kind is `api`;
elsewhere the row points at the vendor's price page and stays `page`/`manual`
until a human confirms it. `compute_cost` reports `cost_source='estimated'`
instead of `'computed'` when the price behind the number is unverified
(`kind='estimate'`), so an invented figure is visible in logs and usage.

### Prices that depend on the time of day (16)

A provider may charge more at some hours: DeepSeek doubled its rates for
01:00–04:00 and 06:00–10:00 UTC on 2026-08-16. One number per rate cannot hold
that — the peak figure overcharges seventeen hours a day and the off-peak figure
undercharges seven — so `registry_models.price_schedule` carries the windows
alongside the base rate:

```json
{"windows": ["01:00-04:00", "06:00-10:00"], "multiplier": 2.0,
 "label": "пиковый тариф", "tz": "UTC"}
```

The stored prices are the rate **outside** every window; inside one, all nine
rate columns are multiplied together (`RegistryModel.priced_at(moment)` returns
the row at the rates in force, and returns `self` for the flat-rate rows, which
is every other row). Windows are UTC minutes, half-open `[start, end)`, and may
wrap past midnight.

Everything that reads a rate reads it at a moment: `compute_cost(..., at=)` uses
the run's start (a long run is billed the rate it was quoted), the dry-run
estimate and the fallback ladder use now, so «дешевле» compares what two rows
would actually charge. The multiplied rates are what the breakdown shows, and
`CostResult.price_factor` / the `cost` block of the `Run` envelope carry the
factor and its label — otherwise the arithmetic in the log contradicts the price
table with no explanation. A provider-reported sum is never multiplied.

No catalog publishes any of this, so the column is human-only: the sync never
writes it (like `input_map` and `extra_params`), and typing a schedule counts as
vouching for the price, which sets `price_source_kind` to `manual` unless the
edit named another. `revert_price` clears it along with the price. A column that
cannot be parsed loads as no schedule and bills the base rate, because a registry
that will not load is worse than a rate that is wrong for a few hours.

### Fallback policy (17)

Requests may carry `fallback = {policy, max_steps, scope}`:

- `policy`: `off` (default, current behavior) | `same` | `cheaper` | `pricier`;
- `max_steps`: how many substitutions to try (default 1);
- `scope`: `provider` (default, same service provider) | `vendor` (same
  model_provider anywhere) | `any`.

Candidates are the active models of the same **task** inside the scope, ordered by
the rate of that task's billing group (`RegistryModel.ladder_price`) — a token sum
orders nothing for image, audio or video rows, where it is zero by construction.
`same` takes the nearest neighbour, `cheaper`/`pricier` step down/up that ladder.
Fallback triggers on: unknown model id, `is_active = 0`, provider disabled or
unconfigured, and provider errors that mean "this model cannot serve the request"
(model not found, unavailable).
It never leaves the task and never retries a prompt-level rejection. The
substitution is explicit in the response (`requested_model_id`, `model_id`,
`fallback_reason`) and in `request_logs`.

## Application identity (36)

**Changed by 42 (ADR-0011).** The identity now belongs to the project: the
router takes `app_url` / `app_name` from the project record the token resolved
to and overwrites whatever the request carried. The request-level fields stay
in every signature and are ignored; who called is `request_logs.project_id`.
What follows describes the forwarding and the journal, which did not change,
and how a request made inside the process (no caller) still behaves.

Every dispatching entry point (MCP tools, `/api/chat|image|tts|transcribe|cli`,
`/api/v1/runs`) accepts `app_url` (the site the application runs on) and
`app_name` (a plain name for apps with no site). The effective identity is
`app_url or app_name` — the site wins because it is verifiable and stable;
both are caller-supplied and untrusted, a grouping key exactly like
`external_user_id`.

- **Forwarding**: adapters that have such a parameter receive it. OpenRouter is
  the only one today: `HTTP-Referer` ← `app_url`, `X-Title` ← `app_name`, set
  per request. A request with no identity is made as the router itself —
  `HTTP-Referer: https://mr.wildcar.org` (`SELF_APP_URL`) with
  `X-Title: model-router-mcp` (`SELF_APP_NAME`); a request identified by URL
  alone sends no `X-Title` rather than mislabelling the app with ours.
- **Journal**: `request_logs.app` stores the effective identity; the `Run`
  envelope carries it as `app`, and the snapshot keeps `app_url`/`app_name` as
  they arrived. `GET /logs?app=` filters by substring (like `user`/`model`),
  `GET /logs/suggest?field=app` feeds the typeahead, and «Расход» groups by
  `app`.
- **`app_url` must be a domain the app owns.** Observed live (2026-08-26,
  posinus): OpenRouter attributes an app by the referer's *domain* and cuts
  the path — `https://dzen.ru/posinus` was recorded as dzen.ru's existing app
  («Autoposting dzen», `https://dzen.ru/`), account gone, our X-Title
  ignored. An app living under someone else's domain identifies with its own
  (posinus now sends `https://wildcar.org` + «Positive news» — recorded
  correctly). Subdomains are distinct apps to OpenRouter — verified live:
  `mr.wildcar.org` and `agentish.wildcar.org` show as two entries — so the
  house pattern is one subdomain of wildcar.org per application. Our journal
  is unaffected either way: it stores what the caller sent.

## Projects, tokens, limits (42–49)

The contract the waves of `docs/adr/0011-projects-tokens-limits.md` build; the
ADR holds the reasoning and the open questions. The client-side change is
described in `docs/project-tokens-for-clients.md`. Waves A and B (42 to 44) and
invitations (51) are implemented; the rest of the section is marked planned.

### Who is calling (42)

- **One gate** (`app.GateMiddleware`), three kinds of path:
  - `/mcp` and `/v1` take `Authorization: Bearer <project token>` and nothing
    else: no console session, and no exemption on an installation without a
    console login. A program is always a project.
  - `/api/*` and `/blobs/*` take a project token or the console's session. A
    session is the operator and is booked to the built-in project `console`
    (`all_models`, no tokens, cannot be suspended). With `WEB_AUTH_HTPASSWD`
    unset the console has no login and an `/api` call without a token is the
    operator too: local development only.
  - a console page takes the session.
  A call from loopback is nobody special. `AUTH_TOKEN` and
  `WEB_AUTH_TRUST_LOOPBACK` are still accepted in `.env` (an unknown key stops
  the service) and read by nothing; startup logs a warning for each.
- **Token.** `mrp_` + 32 random bytes (url-safe). Stored as sha256 with its
  first 10 characters for display; shown once, in the answer to
  `POST /projects/{id}/tokens`. Several may be live per project; revoking one
  is immediate. An unknown and a revoked token answer the same
  `unauthenticated`.
- **Unknown tokens are counted** per client address (`X-Real-IP` from the
  proxy in front, else the peer). After 10 `unauthenticated` answers in 10
  minutes the address gets 429 `too_many_attempts` with `Retry-After` for the
  rest of the window, without a lookup. A token that is live still passes from
  that address and goes through the ordinary check: several projects on one
  host, or an office behind one gateway, share an address, and one of them
  retrying a revoked token must not stop the others. The live set is kept in
  memory, refreshed when a token is issued or revoked and every 60 seconds. A
  request with no token, and a token of a suspended project, are not counted.
  Three counters, each on its own: unknown tokens, wrong invitation codes
  (see «Invitations»), failed console sign-ins (see «Console login»).
- **Project.** `id` (slug `[a-z0-9][a-z0-9-]{1,39}`, immutable), `name`,
  `contact_email`, `status` (`active` | `suspended` | `closed`), `expires_at`
  (a date, inclusive), `app_url`, `app_name`. Anything but an active,
  unexpired project answers `project_suspended`.
- **What a token may reach.** Fail closed: every `/api/v1` route is
  operator-only unless its handler is marked `@project_api`
  (`web/access.py`); a project token elsewhere answers `operator_only`. Open
  to a project: `GET /project`, `POST /chat|decide|image|transcribe|tts|cli`,
  `POST|GET /runs`, `GET|DELETE /runs/{id}`, `POST /blobs`, `GET /blobs/{ref}`
  (+ `/thumb`), `GET /models`, `GET /registry/models`, `GET /registry/tree`,
  `GET /capabilities`, `POST /plan`, `GET /usage`, `GET /usage/export`.
  `tests/test_projects.py` pins this list against the route table.
- **MCP.** Every tool asks for the caller first and refuses to run without
  one. `get_project` (and `GET /api/v1/project`) answers the project's record
  and grant: the first call to make with a new token. Each model carries
  `context_length` (tokens; null when the provider did not say),
  `max_concurrency` and `queue_timeout_s` (null when the connection has no cap).
  `journal` = `{keeps, note, read_by, log_days, file_days}` says what is kept of
  a request; null days mean until the administrator deletes it.
- **The log.** `request_logs.project_id` is written by the router from the
  caller, never from the request; `Run.project_id` carries it. `GET /logs`
  takes `project` (substring), `GET /logs/suggest?field=project` feeds the
  typeahead, `GET /usage` groups by `project` and, for the operator, filters
  by it. A row from before projects has `NULL` until the operator attaches it
  (below); the console's own rows (`channel = 'ui'`) are attached to `console`
  by the migration.

### A project replaces its token (59)

`POST /api/v1/project/token` with a live project token answers 201 `{token,
project_id, note}`, `Cache-Control: no-store`. REST only: an MCP answer goes
into a model's context.

- The old token works until the first request made with the new one; that
  request revokes it. An answer lost on the way therefore locks nobody out.
- Asking again with the old token revokes the replacement that was never used.
- Revoking a token revokes its unused replacement too, so a leaked token cannot
  leave a successor behind.
- Only the calling token is replaced; the project's other tokens stay. A console
  session gets 400.
- The contact address gets the usual letters: one on the first request for a
  replacement, one when the old token is revoked.

### What a caller without credentials is told (50)

A program or an agent that finds the address has to learn, without a token,
that this is an MCP server and how to sign in. What it is told is how to
connect and nothing about the installation: no version, no providers, no
models, no tool list (`/health` stays a bare liveness probe for the same
reason).

- **`GET /llms.txt`** (open, `text/plain`, Markdown inside): the MCP address
  and its transport (Streamable HTTP), the REST prefix, the header
  `Authorization: Bearer <project token>`, that there is no OAuth and no
  client registration, that access is by invitation from the administrator
  and what an invitation link is (see «Invitations»), a client configuration
  example, and the first calls to make with a token (`get_project`,
  `GET /api/v1/project`). It names no person and no address to write to: the
  open text carries no contact. Addresses are absolute, built from the request's
  `Host` and `X-Forwarded-Proto`; a `Host` that is not a plain name with an
  optional port is not echoed and the addresses stay relative.
- **Every 401** carries `WWW-Authenticate: Bearer realm="model-router"` and, in
  the envelope, `hint: {kind: "project_token", see: "/llms.txt"}`: on `/mcp`,
  on `/api/*`, for a missing token and for an unknown or revoked one alike. A
  `Bearer` challenge opens no password dialog in a browser.
- **`/.well-known/*`** (open) answers 404 with the error envelope, `code:
  "not_found"` and the same `hint`. An MCP client that meets a 401 looks there
  for OAuth metadata; until this it was redirected to the login page and got
  HTML.
- **The login page** has one line for programs and agents with a link to
  `/llms.txt`, and says that access is given by the administrator's
  invitation.

### Invitations (51)

Nobody can ask this service for access; the administrator invites. The
reasoning is in ADR-0011, §7a.

**The link.** `/invite/<code>` for a person, `/api/v1/invite/<code>` for a
program, the same code in both. A code is `mri_` + 32 random bytes (url-safe),
shown once when issued and stored as its sha256. Both paths are open in the
gate: the code is the credential and the handler checks it.

**States.** `open` (the application is being filled in) → `submitted` →
`approved` (the project exists, the token is not collected) → `claimed`; or
`rejected`; or `revoked`. The administrator's list also shows `state`, which
is `status` with the clock applied: a live link past `expires_at` is
`expired`. `waiting` is true when somebody waits for the administrator: an
application to decide, or a last message from the applicant.

**The administrator's side** (`/api/v1`, console session; a project token gets
`operator_only`). Every answer but the list is the card: `{invite, fields,
application, missing, offered, resolution, messages}`.

| Endpoint | Does |
|---|---|
| `GET /invites` | the list, newest first, plus `waiting` (a count) |
| `POST /invites` | issue `{note?, days?, offered?, application?}`; the only answer, with `…/link`, that carries `code`, `path`, `url`, `api_url` |
| `GET /invites/{id}` | the card |
| `PATCH /invites/{id}` | `note` at any time; `days` (from now, 1–90) while the link is live; `offered` and `application` until a decision |
| `POST /invites/{id}/link` | a new code; the old link stops working, the application and the thread stay; an expired invitation gets 7 more days |
| `POST /invites/{id}/messages` | `{text}`: a message in the thread |
| `POST /invites/{id}/approve` | `{application?, message?, limit_rub?}`: create the project and its grant; `application` overrides any field; needs `project_id` and `name` after merging; `limit_rub` is the administrator's alone (not a field of the application) and gives the project its monthly limit before a token can be collected; never returns a token |
| `POST /invites/{id}/reject` | `{message?}` |
| `DELETE /invites/{id}` | revoke; a project created by an approval stays |

`offered` is `[{provider | service_provider_id, model_id}]`, at most 200:
the models the applicant is shown. `note` is for the administrator only and
never reaches the applicant. Approval works from `open` as well as from
`submitted`: an administrator, or an agent working for one, may fill the
application in and approve it without a submission. The extended deadline
after approval is at least 7 days, so there is time to come for the token.

**The applicant's side** (open, the code in the path).

| Endpoint | Does |
|---|---|
| `GET /api/v1/invite/{code}` | the view, below; `?wait=N` (whole seconds, 50 at most) holds the answer while `open` or `submitted` until the status changes or the administrator writes. 20 are held at once, the next is answered straight away |
| `PUT /api/v1/invite/{code}/application` | save any of the fields; `null` clears one; only while `open` |
| `POST /api/v1/invite/{code}/messages` | `{text}`: a question to the administrator; while `open`, `submitted` or `approved` |
| `POST /api/v1/invite/{code}/submit` | send for a decision; 400 with `hint.missing` while required fields are empty; repeating it is not an error |
| `POST /api/v1/invite/{code}/token` | once `approved`: `{token, project_id, note, connect}`; the state becomes `claimed` and every later call answers `conflict` |

The view: `{kind: "model-router-invitation", status, expires_at, next,
page_url, actions, fields, application, missing, offered_models, messages}`, plus
`project` (what was granted) and `connect` once approved. `next` says in words
what to do now. `actions` lists only what is allowed in this state, each with
its method and absolute address. `messages` are `{id, from: applicant |
administrator, text, at}`. Nothing is pushed: an answer is read with another
`GET`, and `next` tells an agent to say so to its person before it stops.
`page_url` is the page to show that person before `submit`. `decision_usually`
is `INVITE_DECISION_USUALLY`, the administrator's own words, absent when unset.
`connect` holds the addresses, the header as a pattern (the token is in the
field `token` and nowhere else), the paths under `/v1`, `docs` (`/llms.txt`) and
a line on networks and proxies.

The application:

| Field | Type | Required | `source` |
|---|---|---|---|
| `name` | string, 200 | yes | person |
| `project_id` | slug, 2–40 | no; the administrator sets it otherwise | either |
| `contact_email` | string | yes | person |
| `purpose` | string, 4000 | yes | person |
| `tasks` | list of task names | unless `models` is filled | either |
| `models` | `[{provider, model_id}]`, each from `offered_models` | no | either |
| `perimeter` | `internal` \| `national` \| `foreign` | yes; asked only when the installation has a provider nearer than `foreign`. The older boolean `perimeter_only` is accepted: true is `internal`, false `foreign` | person |
| `volume` | string, 1000 | no | person |
| `expires_at` | date | no | person |
| `interface` | `mcp` \| `rest` | no | either |
| `app_url`, `app_name` | string | no | either |

`source: person` is an instruction to an agent: the answer comes from the
person it works for. A bad value answers 400 with `hint.field`.
`offered_models` entries are `{provider, model_id, display_name, tasks,
perimeter: internal | national | foreign}`; a row retired since the invitation was written
is no longer listed.

**The page** `/invite/{code}` renders the same state as forms, with no script:
`POST /invite/{code}` saves (and, with the «Отправить» button, submits),
`POST /invite/{code}/message` writes to the thread, `POST /invite/{code}/token`
shows the token, once, with a client configuration. A refusal re-renders the
page with what was typed.

**Guards.**

- A wrong, unknown or revoked code answers 404 and is counted per client
  address; after 10 in 10 minutes the address gets 429 `too_many_attempts`
  without a lookup. A real code that ran out answers 410 `invite_expired`.
- A request body is read up to 64 KB.
- At most 50 messages from the applicant per invitation, 4000 characters each.
- Every answer on these paths is `Cache-Control: no-store`,
  `Referrer-Policy: no-referrer`; the page adds a Content-Security-Policy
  (`default-src 'none'; style-src 'self'; form-action 'self'`) and
  `X-Frame-Options: DENY`.
- The code is masked in the application's log.
- The administrator's channels get a notice (code `invite_event`, mutable in
  `NOTIFY_MUTE_CODES`) when an application is submitted, a message arrives or
  a token is collected: one per invitation and kind within the cooldown, with
  the administrator's own note and a link to the console, and nothing the
  applicant typed. «Обзор» lists «Приглашения ждут ответа: N».

The console screen is «Приглашения» (`/invites`). The link is shown there
once, when issued; the token never.

### The grant (43)

- `project_models` lists (service provider, model id) pairs; there is no grant
  by provider or by tier. `ModelRouter` reads it once per plan and everything
  is bounded by it: a pinned id (resolved to the granted pair when two
  providers serve the same id), the unhinted scan, the configured
  `DEFAULT_*_MODEL`, the fallback ladder and the dry run.
- A pinned id outside the grant is `model_not_allowed` whether or not the
  registry has such a row, and whether or not a fallback policy was sent: a
  model that was not given is not a dead model to step around. An unpinned
  request the grant cannot serve (no granted model for the task, or none on
  the provider named in the hint) is `model_not_allowed` too.
- Reads are narrowed by the same set: `list_models`, `/models`,
  `/registry/models` (rows and facets), `/registry/tree`, `/capabilities`
  (only the providers the project holds a model of; no environment variable
  names, price pages or server settings), `/plan` (`considered`, `candidates`).
  `get_usage`, `/usage`, `/usage/export` answer for the project's own rows.
- Runs are the project's own: another project's `run_id` answers 404 on read
  and on cancel, the list shows only its own, and a `client_request_id` is
  unique per project, not per installation.
- A parameter that names the model past the registry row (an adapter's
  `MODEL_PARAMS`; today `model` of `claude-cli`) is `model_not_allowed` for a
  project, with `hint: {kind: "drop_param", param}`: no row stands behind the
  name, so nothing could have granted it. The operator may still send it.
- A project is not told how the installation is set up: an error's
  `hint.env_var` is dropped (in the envelope and in the MCP error text),
  `/plan` returns no `warnings`, and the `available` / `configured` flags of
  `/capabilities.tasks` are computed from the project's own providers.
- Not owned: a stored file. `/blobs/{ref}` is readable by any caller that
  holds the ref, and a ref can be attached to any project's run. Refs are
  random (uuid4) and no project endpoint lists another project's; ownership of
  blobs is not implemented.
- Code that runs with no caller at all (a test driving `ModelRouter`, a job
  inside the process) is unrestricted and logs `project_id = NULL`. Nothing
  reachable over the network produces that state.

### Administration (operator only)

| Endpoint | Does |
|---|---|
| `GET /projects` | list with counts: models, live tokens, last use |
| `POST /projects` | create `{id, name, contact_email?, expires_at?, app_url?, app_name?}` |
| `GET /projects/{id}` | the card: `project`, `tokens` (no hashes), `models`, `log_models` |
| `PATCH /projects/{id}` | only the fields sent; an explicit `null` clears |
| `POST /projects/{id}/tokens` | issue `{label}`; the only answer that carries `token` |
| `DELETE /projects/{id}/tokens/{token_id}` | revoke |
| `PUT /projects/{id}/models` | replace the grant with `{models: [{service_provider_id, model_id}]}` |
| `GET /projects/unassigned-logs` | identities on rows with no project: `{field: app\|client_id, value, rows, last_at}` |
| `POST /projects/{id}/assign-logs` | attach those rows: `{field, value}` |

`log_models` is what the project's rows ran on; with `assign-logs` it is how a
grant is filled for an application that called before projects existed. The
console screen is «Проекты» (`/projects`).

### Providers as rows and the perimeter (44)

**A connection is a row.** `service_providers` rows with `adapter =
'openai-compat'` are created, edited and deleted in the console; one
`OpenAICompatAdapter` instance serves each, and a new or changed row answers
the next request without a restart. The providers this build ships stay as they
are: described by the code and the settings, only switched on and off.

| Field | Meaning |
|---|---|
| `id` | slug `[a-z][a-z0-9-]{1,39}`, unique among all providers; fixed once created (it is in the log and in the key's name) |
| `display_name` | shown in the console |
| `base_url` | `http(s)://…`, the root that has `/chat/completions` under it (usually ends in `/v1`) |
| `perimeter` | `internal` (a server inside the network the installation's data must stay in), `national` (a hosted service in the same country) or `foreign` (a hosted service abroad). `external`, the name of `foreign` while there were two, is accepted and read as it |
| `catalog_scope` | `full` (the model list is mirrored into the registry) or `browse` (asked on demand, ADR-0008); defaults to `full` for `internal`, `browse` for the other two |

- **The key** is never stored and never sent to the console. The adapter reads
  `PROVIDER_<ID>_API_KEY` (`vllm-1` → `PROVIDER_VLLM_1_API_KEY`) from the
  process environment, then from `.env`, once per process: a key added later
  needs a restart. These are the only undeclared keys `.env` may hold; any
  other unknown key still stops the start.
- **Configured** means an address, and a key unless the row is `internal`: a
  self-hosted server commonly takes none. An `external` row without a key reads
  «не настроен» and names its variable.
- **Internal rows are called with `trust_env=False`**: a host may carry proxy
  variables for other software, and a request to an inside server is never
  handed to a proxy.
- **Tasks**: `text-to-text`, `image-to-text` (pictures inline as data URIs, a
  server is never handed a link), `text-to-image` (`POST /images/generations`),
  `image-to-image` (`POST /images/edits`, multipart, `mask` by role).
  Parameters: `temperature`, `max_tokens`, `top_p` for chat, plus the rest of
  OpenAI's chat schema forwarded as sent (`PASSTHROUGH_PARAMS`: `stop`, `seed`,
  `response_format`, `tools`, `tool_choice` and the others listed under «The
  OpenAI-compatible API»); `size`, `quality`, `n` for images; a row's
  `extra_params` lets a server's own knobs through. An answer may be function
  calls with no text. With a listener installed (`domain/stream.py`) a chat is
  requested as a stream and relayed chunk by chunk.
- **Catalog** (`GET /models`): ids, `context_length` / `max_model_len` when
  given, tasks from an OpenRouter-shaped `architecture` block when given, else
  embeddings or `text-to-text` by the id (55). Rows of an `internal` provider are free as a fact (zero
  rates, confirmed provenance), so they take part in automatic selection and
  their runs are `computed` at zero. Rows of an `external` one carry no price
  (`unknown`) until an operator types one.
- **A mirrored catalog lists everything the server holds.** A server that
  keeps OCR models beside chat ones (an Ollama) lists them all as plain ids,
  and with `full` each becomes a free `text-to-text` row an unpinned chat may
  be routed to. So did embedding models until (55); one whose id does not say
  what it is still does, until its tasks are set by hand. The operator retires such rows, and the retirement holds (next
  item); `browse` is the other way, where nothing is stored until adopted. The
  form says so.
- **An operator's retirement holds in every scope.** «Снять с учёта» in the
  console and the sweep of unconfirmed rows write `retired_by = 'operator'`,
  and no catalog sync re-activates such a row, whether or not the server lists
  it (`SyncReport.kept_retired` counts them). The ways back are the
  operator's: «Вернуть в реестр» on the «снятые» filter (`bulk` action
  `restore`, which clears the mark) and adoption from the provider's answer.
  A row the catalog itself lost (`retired_by` empty) still comes back when the
  catalog lists it again. Until 2026-11-28 a mirrored catalog revived a row
  retired by hand at the next sync.
- **Cost of an `external` row.** When the answer carries `usage.cost` and the
  row has no confirmed price, that sum is booked as `cost_usd` with
  `cost_source = 'estimated'` and kept in `provider_cost_usd`: for a gateway it
  is the upstream list price, not its own debit (ADR-0011). A row with a
  confirmed price is priced from the registry and the provider's figure stays
  beside it. A row or a connection with a `cost_factor` is booked through it
  instead, see «Roubles and the monthly limit».
- **`default_params`** on a registry row: a JSON object merged into the payload
  underneath whatever the caller sent (a caller's key replaces the row's key).
  Human-only like `input_map`: a catalog sync never writes it. `model`,
  `messages` and `prompt` are refused as keys; at most 4000 characters. Read by
  `openai-compat` only. Two cases seen: a self-hosted Qwen behind vLLM needs
  `{"chat_template_kwargs": {"enable_thinking": false}}`, and the same model
  behind Ollama's `/v1` needs `{"reasoning_effort": "none"}` (its `think`
  field is ignored on that path).

**The perimeter.** Every provider row has a `perimeter`; of the built-in ones
`local` is `internal`, `yandex` is `national` and the rest are `foreign` (the
CLI engines run here and send their prompt to their vendor). A project has a
`perimeter` too, the widest one its data may reach; each contains the nearer
ones, and `foreign`, the default, is no border. «Outside» below means beyond
the project's perimeter. A project with a border:

- is refused with `outside_perimeter` (403, not retriable, `hint.kind =
  "outside_perimeter"`) when it pins a pair served from outside,
  whether or not the pair is in its grant, and before any fallback policy is
  looked at;
- gets the inside row when one id is served from both sides;
- is routed among inside rows only when it names no model, and the fallback
  ladder never steps outside; when every model it holds for the task (on the
  provider it named, if it named one) is outside, the answer is
  `outside_perimeter` rather than «no provider»;
- does not see outside rows in `list_models`, `/models`, `/registry/models`,
  `/registry/tree`, `/capabilities`, or in the `models` of `get_project`; the
  dry run lists inside rows only and names the reason.

The built-in `console` project cannot be given a border. A provider's value
that cannot be read counts as `foreign`, so a broken row fails closed. The
column `projects.perimeter_only` stays and is set for every border, so a build
rolled back to two perimeters confines a `national` project to the network. In
the API `perimeter_only` is the older name: true is `internal`, false is
`foreign`, and `perimeter` wins when both are sent.

| Endpoint (operator only) | Does |
|---|---|
| `GET /registry/providers` | every provider with `perimeter`, `catalog_scope`, `editable` |
| `POST /registry/providers` | create `{id, display_name, base_url, perimeter, catalog_scope?, pricing_url?}`; answers the card with `env_var`, `configured` and `sync`, the report of one catalog read |
| `PATCH /registry/providers/{id}` | `enabled` for any provider; the row fields for an `openai-compat` one only (400 for a built-in); a field change rebuilds the adapter and reads the catalog again |
| `DELETE /registry/providers/{id}` | an `openai-compat` row with its registry rows and grants; the log keeps its rows |
| `POST /projects`, `PATCH /projects/{id}` | accept `perimeter` |
| `GET /projects/{id}` | also `outside_providers`, the providers beyond the project's perimeter, so the card marks granted models it cannot reach |
| `PATCH /registry/models/{provider}/{model}` | accepts `default_params` (`{}` clears) and `context_length` (tokens, the answer included; 0 clears). The number a catalog reports wins at the next sync; Ollama reports none |

Console: «Подключения» has the «Периметр» column and the «Новое подключение»
window (it names the key's variable as the id is typed); «Проекты» has the
«Периметр» list on the creation form and on the card; a model card of
such a connection has «Параметры по умолчанию».

Not built in this wave: mapping a gateway's image-model schemas
(`GET /images/models`) to parameters the way Replicate's are, embeddings and
reranking (owner, 2026-11-28: not routed for now), and everything listed
below.

### Roubles and the monthly limit (46)

Wave D of ADR-0011. Dollars stay what every existing report is counted in;
roubles are what a limit is counted in.

**Currency of a provider.** `service_providers.currency` is `USD` or `RUB`
(`USD` for everything this build ships; settable on an `openai-compat` row).
The rates of a registry row are in its provider's currency, and so is the
arithmetic `compute_cost` does on them.

**Factors.** `cost_factor` turns the sum a provider reports (`usage.cost`)
into what it debits, in the provider's currency. BotHub reports the upstream
list price in dollars and debits roubles, and the ratio differs per model
(ADR-0011), so the factor lives on the registry row, with a default on the
connection. Human-only: no catalog sync writes it.

**The debit named in the answer.** `service_providers.caps_price` is what a
million of the gateway's own units (BotHub's caps) costs, in the connection's
currency; NULL = off. With it set every chat, embeddings and image
request of the connection, streamed or not, asks for the debit (`"bothub": {"include_usage": true}`), and
an answer that carries `usage.bothub.caps` is booked as `caps × caps_price /
1e6`, `cost_source = 'provider'`, ahead of everything in the table below: a
sum that was charged outranks any price or factor kept by hand. An answer
without caps falls through to the table. An image
edit is a form and carries the field as JSON text. The
units are whole numbers rounded up, so a run is overstated by less than one.
A connection without `caps_price` is never sent the extra field.

Otherwise, for a finished request that carried `usage.cost`, in this order:

| The row has | Booked | `cost_source` |
|---|---|---|
| its own `cost_factor` | `usage.cost × factor` | `provider` |
| a confirmed price | the registry arithmetic, as before | `computed` |
| nothing, the connection has a `cost_factor` | `usage.cost × factor` | `estimated` |
| nothing, the connection is `USD` | `usage.cost` as it came (wave B) | `estimated` |
| nothing, the connection is `RUB` | nothing | `unpriced` |

`usage.cost` itself stays in `provider_cost_usd` in every case. A sum booked
through a factor or from caps is marked `pricing_mode = 'provider_factor'` on the row and
`cost.factored` in the `Run` envelope. The reconciliation («разошлось с
поставщиком») leaves out such rows, where the two figures differ on purpose,
and rows whose native currency is not the dollar, where they are in different
units.

**Two figures on a row.** `request_logs` gains `cost_rub`, `cost_currency`,
`fx_rate`, `fx_date`:

- a `USD` provider: `cost_usd` is native, `cost_rub = cost_usd × rate`;
- a `RUB` provider: `cost_rub` is native, `cost_usd = cost_rub / rate`;
- `fx_rate` / `fx_date` are the rate used and the day it was set for. With no
  rate known at all `cost_rub` of a dollar row is NULL and `cost_usd` of a
  rouble row is 0; «Обзор» lists that as work to do;
- a failed run the provider charged for keeps its tokens and its cost on the
  error row and counts against the limit: an answer that ended with
  `response_truncated`, `content_filter` or `empty_response` and carried
  `usage`. `openai-compat`, `deepseek` and `anthropic-api` price it like an
  answered run; `openrouter` books `usage.cost`, the sum it charged, and
  nothing without one. A Claude refusal before any output is booked only in
  the categories Anthropic bills (`BILLED_REFUSALS`). Other failures cost
  nothing, or stay `cost_unknown`;
- `unpriced`, `cost_unknown` and other failed rows carry no `cost_rub`: a gap is not
  a zero. Rows written before this wave have none either, nothing is
  backfilled.

**The rate.** `fx_rates(date, usd_rub, source, fetched_at)`. With
`FX_SOURCE=cbr` (the default; any word other than `cbr` and `off` stops the
start) the service reads the Central Bank's daily feed
(`FX_CBR_URL`) right after start and every `FX_REFRESH_INTERVAL_SECONDS` (6
hours), without holding the start back, and keeps one row per date the feed
names. `FX_SOURCE=off` never calls out. A
request is priced at the latest rate dated on or before its day, else at the
earliest later one. The operator may type a rate for a date (`source =
'manual'`); a later successful read of the same date replaces it.

**The limit.** `projects.limit_rub` (NULL = none) bounds a calendar month, UTC,
of the project's `cost_rub` over rows whose source is real money (`computed`,
`provider`, `manual`, `estimated`, `amortized`; never `provider_notional`).

- Checked when the request is planned, before any provider is called. A
  request already in flight may overshoot; nothing is reserved.
- Spent means `spent >= limit`. From then on a model that can cost money is
  refused with `limit_exceeded` (402, not retriable, `hint = {kind:
  "limit_exceeded", project, limit_rub, spent_rub, period_end, resets_at, see:
  "get_project"}`), pinned or not, before any fallback policy is looked at.
- What moves no money keeps answering (the owner's rule: local models, and
  since 2026-12-22 subscriptions). A subscription model is one whose adapter
  says so (`on_subscription`: `codex-oauth` always, the CLI engines by
  `CLAUDE_CLI_SUBSCRIPTION` and `CODEX_CLI_SUBSCRIPTION`, both true by
  default) and whose row has neither a price nor a `cost_factor` written on it.
  Local means all four of: served from an `internal` connection,
  every rate zero with a confirmed origin, priced per request, no
  `cost_factor`. A zero-priced row of an outside provider is not one: the
  provider may name a sum of its own for the run, and that sum is booked.
- An unpinned request and the fallback ladder range over those rows only;
  when the project holds none for the task the answer is `limit_exceeded`,
  and when it holds one that is switched off the answer is about the provider.
- A pinned id that the project also holds as a local row is served from that
  row, the way an inside row is taken for a perimeter-only project.
- `limit_rub = 0` is a project that may only use local and subscription models.
- The built-in `console` project has no limit and cannot be given one.
- A `limit_exceeded` refusal is logged like any other failure and is not sent
  to the operator's channels: the threshold notice below already said it, once.

**Thresholds.** `projects.alert_thresholds`, per cent of the limit, `"80,100"`
by default, `""` for none. After a priced request the month's spend is
compared with each; a threshold crossed for the first time in this period and
at this limit (`project_alerts`, so a raised limit can be crossed again)
sends, once:

- a letter to the project's `contact_email` through the SMTP server of
  «Оповещения» (`NOTIFY_SMTP_HOST`; the letter does not need
  `NOTIFY_EMAIL_TO`). It names the project, the share, the two sums, the
  period and what happens at the limit. No address of the console;
- a notice to the operator's channels under the code `limit_threshold`
  (`NOTIFY_MUTE_CODES` silences it).

With no SMTP server or no address the letter is skipped and the operator's
notice says so.

**Summary letters (55).** `projects.report_every` is `day`, `week` or empty
(the default: no letter). The letter goes to `contact_email` through the same
SMTP server and covers the last finished UTC day or Monday-to-Sunday week:
requests and failures, tokens, roubles, the same by model (15 busiest by cost),
the five most frequent error codes, the month so far against the limit.

- Money follows the limit's rule, so the two cannot disagree. Successful
  requests it leaves out (a subscription, no known price) are counted apart.
- Letters go out from 06:00 UTC; a timer looks every ten minutes. Turned on
  later in the day, the first letter covers the last finished period at once.
- `project_reports` holds one row per project, pace and period: a sent letter
  is not repeated after a restart, a failed one is retried hourly, five times.
- A live project is written to even when it made no request. A suspended,
  closed or expired one only when the period has some; a project created after
  the period never.
- The card says when there is no mail server or no address, and what became
  of the last letter.

**What a project reads.** `get_project` / `GET /api/v1/project` add
`limit_rub`, `spent_rub`, `limit_left_rub` (NULL without a limit),
`period_start`, `period_end`, `alert_thresholds`, `report_every`. A finished run carries
`cost_rub` next to `cost_usd` (MCP) and `cost.rub`, `cost.currency`,
`cost.fx_rate`, `cost.fx_date` in the `Run` envelope; `cost.breakdown` is in
`cost.currency`. `/usage` adds `confirmed_rub`, `unconfirmed_rub`,
`total_rub` per bucket and in the totals; `get_usage` adds `total_cost_rub`.
The estimate of a dry run carries `currency`; for a model booked through a
factor, or from caps with no price in the registry, it has no `value` and says the cost is known after the answer.

A project is not shown a factor, a `caps_price` or a connection's currency anywhere: not in
the model lists, `/capabilities`, the dry run, or a run's `cost.breakdown`
(where the factor term is folded into one total for a project token). It can
still divide `cost.rub` by `cost.provider_value`; both were a project's to read
before factors existed, and the ratio is left derivable on purpose.

| Endpoint (operator only) | Does |
|---|---|
| `POST /projects`, `PATCH /projects/{id}` | accept `limit_rub` (number or null), `alert_thresholds` (list of whole per cents, 1 to 100) and `report_every` (`day`, `week` or null) |
| `GET /projects`, `GET /projects/{id}` | `spend` = `{limit_rub, spent_rub, limit_left_rub, period_start, period_end}`; the card also lists `unfactored`, the granted pairs whose spend cannot reach the limit (a `RUB` connection, no factor on the row or the connection, no `caps_price`, no confirmed price), `report` = `{letters, last}` (is there a mail server, the last summary letter) and `openai_models`, the names the project writes in `model` on `/v1` |
| `POST /registry/providers`, `PATCH /registry/providers/{id}` | accept `currency`, `cost_factor` and `caps_price` (positive number or null) on an `openai-compat` row |
| `PATCH /registry/models/{provider}/{model}` | accepts `cost_factor` (positive number; null clears) |
| `GET /fx` | the rate in force today, its date and source, how old it is, the last failed read, the last 30 rows |
| `PUT /fx` | `{usd_rub, date?}`: a rate typed by hand |
| `POST /fx/refresh` | read the feed now; answers the row or the failure |

Console: «Проекты» shows spent and limit in the list and has «Лимит в месяц,
₽», «Пороги писем, %», «Сводка на почту» and «Подключение» (the `/v1` address
and a `curl` example with a granted model) on the card; «Подключения» has «Валюта» and
«Множитель» on an editable row and the rate with «Обновить» and a field for a
manual value; a model card has «Множитель к сумме поставщика»; the journal
shows roubles beside dollars; «Приглашения» has «Лимит в месяц при одобрении».

### Requests and letters (47)

Wave E of ADR-0011. A project that has a token asks for a change with it;
nothing changes until the operator decides.

| MCP tool | REST (project token) | Does |
|---|---|---|
| `request_change` | `POST /project/requests` | open a request: `{kind, models_add?, models_remove?, limit_rub?, message?}` |
| `list_requests` | `GET /project/requests` | the project's requests, open ones first |
| `get_request` | `GET /project/requests/{id}` | one request with its thread |
| `reply_request` | `POST /project/requests/{id}/messages` | `{text}` in the thread of an open request |
| `withdraw_request` | `POST /project/requests/{id}/withdraw` | take an open request back |

- `kind` is `models` (either list, or both), `limit` (`limit_rub`; null or left
  out asks for no limit) or `message` (a question in words). One request, one
  matter: fields of another kind are `bad_request`.
- A model to remove must be in the grant; one already granted is dropped from
  `models_add`, and a request with nothing left is refused. A pair the
  registry does not have is accepted without a word: saying so would let a
  token enumerate the registry. The operator sees it marked.
- `status`: `open` → `approved` | `changed` (approved with the operator's
  edits) | `rejected` | `withdrawn`. `asked` and `granted` stand side by side.
  `waiting_for` is `operator`, or `project` when the operator wrote last.
- `get_project` carries `open_requests`. The hints of `model_not_allowed`,
  `outside_perimeter` and `limit_exceeded` carry `ask: "request_change"`.
- At most 10 open requests a project, 50 messages of the project in one
  request, 4000 characters each. Another project's request is `not_found`.
- A project is never told the console login of whoever decided.

| Endpoint (operator only) | Does |
|---|---|
| `GET /requests?project=&status=` | the queue; `waiting` counts the open ones whose last word is the project's |
| `GET /requests/{id}` | the card: `request`, `project`, `now` (grant and limit), `models_add` / `models_remove` with `in_registry` and `fenced`, `messages`, `letters` |
| `POST /requests/{id}/messages` | `{text}` |
| `POST /requests/{id}/approve` | `{models_add?, models_remove?, limit_rub?, message?}`; a field that was sent replaces what was asked, on a `message` request too |
| `POST /requests/{id}/reject` | `{message}`, required |

A decision and the change it makes are one transaction, and a request is
decided once (`conflict` after). The grant is changed by the difference, so a
model added on the card meanwhile stays. A model that is not an active
registry row is refused at approval. A change of the grant or the limit made on
the project card is stored as a request opened and resolved by the operator
(`opened_by`), in the same transaction; the card's «История изменений» shows
both kinds and the invitation the project came by.

Console: «Заявки» (`/requests`), with the number that wait beside it in the
navigation and a line in «Обзор».

**Letters**, through the SMTP sender of `NOTIFY_SMTP_*`:

| To | When |
|---|---|
| the applicant (`contact_email` of the application) | the administrator replied, approved or rejected |
| the project (`contact_email`) | a request was received, replied to or decided; a token was issued in the console or revoked; seven days or less are left before `expires_at` (once per date, retried while the mail server fails) |

A letter carries the operator's words and what was changed; never a token, an
invitation link or the console's address. An applicant's own actions cause no
letter: the address in an application is unproven, and the service must not
write to strangers at somebody else's wish. Sending never delays or fails the
action; the outcome is in `GET /notifications` under the code `letter`. The
operator's channels get `project_request` for a new request or message,
throttled per project and kind, with nothing the project typed.

### The owner of a server goes first (48)

Wave F of ADR-0011, for a server the router is a guest on. Four settings of an
`openai-compat` connection; none is set by default, and then requests go out as
before.

| Field | Meaning |
|---|---|
| `max_concurrency` | requests the router sends at once, 1 to 1000; null = no cap |
| `queue_timeout_s` | whole seconds a request may wait for its turn, 0 to 240; null = 30, 0 = do not wait |
| `load_probe` | `none` or `vllm`: read the server's queue before sending |
| `priority` | whole number sent as `priority` in a chat request; null = not sent |

- **The cap** counts every task of the connection, a streamed answer until its
  end. Above it requests stand in line in the router, first come, first
  served; projects have no rank among themselves.
- **The probe** reads `vllm:num_requests_waiting` at `/metrics` (beside `/v1`,
  2 s at most), summed over models and engines. While it is above zero the
  request keeps its slot and waits, looking again every second. A server that
  does not answer the probe is sent the request anyway, and the timeline says so.
- **The deadline** is one for the line and the probe together. Past it the
  answer is `provider_busy` (503, retriable, `retry_after_s` about as long as a
  run there takes, and a `Retry-After` header): nothing was sent, the cost is
  zero. A fallback policy may answer it, on another provider only: another
  model of the same one stands in the same line.
- **The priority** of the row wins over anything a caller or `default_params`
  sent. vLLM serves lower numbers first and takes a non-zero one only when
  started with `--scheduling-policy priority`; otherwise it refuses the request.
- The wait is a `queue` step of the timeline and `queued_ms` on the attempt,
  and is part of `latency_ms`.
- Saving these four does not rebuild the adapter or read the catalog; a new
  cap takes effect at once, on the line too.

`GET /registry/providers` and `/capabilities` carry the settings and `load`
(`{in_flight, waiting}`) for the operator; a project token is shown neither.
Console: «Подключения» has the «Нагрузка» column and the fields on the form.

### Rent (49)

A provider paid by the month (a rented server, a ChatGPT subscription) has a
payment: a row of `subscriptions` with `name`, `monthly_cost`, `currency`
(`USD` | `RUB`), `basis` (`tokens` | `seconds` | `requests`), `router_share`
(more than 0, at most 1: the part of the bill that is the router's, typed by
the operator) and the first and last month it was paid, `YYYY-MM`, UTC. A
provider may have several.

- **A request** to a provider with a payment in force that nobody charged or
  priced is booked at zero with `cost_source = 'rent'`. A price on the row, a
  factor or a sum the provider names stays as it was. Nothing changes in who
  may call it past a spent limit.
- **A month** is worth `monthly_cost × router_share`, in roubles at the rate of
  the month's last day (today's, while it runs), and is divided in proportion
  to the units of each project's successful requests, to the kopeck. The whole
  sum is divided however little was used; with no use at all it stays
  undivided. `seconds` is the time the requests took, the wait in the queue
  included. Requests without units (a picture has no tokens) are counted and
  shown, so that the operator picks another basis.
- **The close.** An hourly timer closes a month three hours after it ends:
  `rent_closings` and `rent_allocations` keep the figures, and a later change
  of the payment does not touch them. A dollar payment waits until there is a
  rate. A payment entered later closes its past months from the journal. The
  operator can count a finished month anew.
- **Never in `limit_rub`**, in the spend totals, or in what a project reads.

| Endpoint (operator only) | Does |
|---|---|
| `GET /rent?month=` | `{month, current, months, payments, items, by_project}`; an item has `amount_rub`, `unallocated_rub`, `closed_at`, `requests_without_units` and `projects[] {project_id, name, requests, units, share, amount_rub}` |
| `POST /rent/payments`, `PATCH /rent/payments/{id}` | `{provider_id, name, monthly_cost, currency, basis, router_share, first_month, last_month}` |
| `DELETE /rent/payments/{id}` | only while it has no closed month; otherwise set `last_month` |
| `POST /rent/payments/{id}/months/{month}/close` | count a finished month anew |

`/usage` totals and rows add `rent_requests`. Console: «Расход», «Помесячная
оплата».

Error codes, in the existing envelope.

| Code | Status | Raised when |
|---|---|---|
| `unauthenticated` | 401 | no token, an unknown or revoked one; `hint` is `{kind: "project_token", see: "/llms.txt"}` and the answer has `WWW-Authenticate: Bearer` |
| `project_suspended` | 403 | the project is suspended, closed or past `expires_at` |
| `operator_only` | 403 | a project token on an administrative endpoint |
| `model_not_allowed` | 403 | the pair is not in the project's grant, or the grant has nothing for the task; `hint` is `{kind: "not_granted", project, see: "get_project", ask: "request_change"}` |
| `outside_perimeter` | 403 | a project pinned a pair served from beyond its perimeter, or every model it holds for the task is outside; `hint` is `{kind: "outside_perimeter", project, perimeter, see: "get_project", ask: "request_change"}` |
| `limit_exceeded` | 402 | the month's `limit_rub` is spent and the model asked for can cost money (or the project holds no free one for the task); not retriable; `hint` is `{kind: "limit_exceeded", project, limit_rub, spent_rub, period_end, resets_at, see: "get_project", ask: "request_change"}` |
| `provider_busy` | 503 | no slot on a capped provider inside `queue_timeout_s`, or its owner's queue did not empty in that time; retriable, `retry_after_s` |

## Web contract (18–20)

Wave 0 of `docs/UI_CONCEPT_v2.md`. The console is one consumer of it; MCP and
any other caller see the same shapes.

### Prefix and envelopes

- `/api/v1` is the contract. The bare `/api` prefix serves the same router so a
  page loaded before a restart keeps working; new work targets `/api/v1`.
- Lists answer `{items, total, next_cursor, facets}` — a bare array has nowhere
  to carry the total, the cursor or the facet counts.
- Money is never returned without `cost_source`.
- `/health` is public and says `{"status": "ok"}` only. Version and provider
  inventory are a map of the installation and move behind the auth gate.

### Console login

- `WEB_AUTH_HTPASSWD` set: every path except `/health`, `/public/blobs/*`,
  `/login`, the two stylesheets, `/llms.txt` and `/.well-known/*` (see «What a
  caller without credentials is told») and the invitation links `/invite/*`
  and `/api/v1/invite/*` (see «Invitations») needs a session, or on `/api/*` and
  `/blobs/*` a project token (see «Who is calling»); `/mcp` takes a project
  token only. A page `GET` without a session answers 303 to
  `/login?next=<path>`; anything else answers 401 with
  `{"error": {"code": "unauthenticated", …}}`, and the console's API client
  turns that into the same redirect. Unset: the console is open (local dev).
- `/login` is a plain form (`autocomplete="username"` / `"current-password"`) so
  password managers fill it. Users come from the htpasswd file (apr1, `{SHA}`,
  bcrypt when the module is installed). `next` accepts only a same-site path.
- The session is an `HttpOnly`, `SameSite=Lax` cookie `user.expiry.HMAC`, the
  HMAC also covering the user's current hash: a changed password ends old
  sessions. Lifetime `WEB_AUTH_SESSION_DAYS` (30). Key: `WEB_AUTH_SECRET`, else
  generated once into `web_session.key` beside the database.
- 10 failed sign-ins from one address in 10 minutes answer 429 for the rest of
  the window. `POST /logout` clears the cookie.
- A request on loopback gets no exemption (it had one until ADR-0011): a
  service on this host calling `127.0.0.1:8088` is a project and sends its
  token.

### The `Run` envelope

One shape for a run whether it just executed or is read back from the log, built
by `web/views.run_from_dispatch` and `web/views.run_from_log`;
`tests/test_web_views.py` fails if their key sets diverge. Fields: `run_id`,
`log_id`, `status`, `modality`, `channel`, `tool`, `client_id`,
`model {provider, model_id, display_name}`, `requested_model`,
`fallback {kind, trigger, reason}`, `usage {prompt, completion, total,
cache_read, cache_write, reasoning, audio_seconds, images, characters, raw}`,
`cost {value, source, breakdown[]}`, `latency_ms`, `attempts`,
`provider_status`, `provider_request_id`, `finish_reason`, `created_at`,
`finished_at`, `text`, `request {…}`, `request_ref`, `steps[]`, `attachments[]`,
`ignored_params[]`, `error`.

`request` is the question next to the answer: `text` (+ `text_truncated`),
`messages[]` (+ `dropped_messages`), `params`, the caller's `model_id`, `tier`
and `provider_hint`, the `fallback` policy, `attachments[]` with download links,
`client_request_id` and `batch_id`. It is stored as a snapshot in
`request_logs.request_json` when the row is opened, so a run that failed before
any provider was called still says what was asked, and a replay is not
re-derived from today's registry and defaults. Text is cut at 4000 characters
and the history at 50 messages, with the cut stated on screen. Rows written
before the column show the `request_text` they have and nothing invented.

A model is addressed by the pair (service provider + model id), never by the id
alone. `fallback.kind` distinguishes a substitution planned before the call
(`planned`) from one that followed a failure (`after_failure`): they cost
differently. `steps[]` is the two-level timeline — provider attempts, each with
the HTTP retries inside it, their upstream status and the wait the provider
asked for.

### Error envelope

Every failure is a `RouterError` subclass carrying `code`, `http_status`,
`retriable` and, where useful, `provider`, `model_id`, `provider_status`,
`retry_after_s` and a `hint`. One app-level handler renders
`{"error": {type, code, message, provider, model_id, log_id, retriable,
provider_status, retry_after_s, hint}}`.

| Code | Status | Raised when |
|---|---|---|
| `bad_request` | 400 | caller sent a malformed value, or a model was asked for a task its row does not declare |
| `unsupported_parameter` | 400 | the request carries `tools`, `functions` or a non-text `response_format` and the model's adapter would drop it; refused before the provider is called |
| `stream_interrupted` | 502 | a provider stopped after part of a streamed answer had gone out; never retried by a fallback policy, the row keeps `cost_unknown` |
| `not_found` | 404 | log entry or blob does not exist |
| `invite_expired` | 410 | an invitation link past its date (a revoked or unknown one is `not_found`) |
| `too_many_attempts` | 429 | ten unknown tokens, or ten wrong invitation codes, from one address in ten minutes; `retry_after_s` and a `Retry-After` header say how long |
| `too_many_requests` | 429 | answered by the proxy in front, not by the application: one address over the request or connection limit of the nginx template; `retry_after_s: 1`, no `log_id` |
| `unknown_model` | 404 | no registry row for the model id |
| `model_retired` / `provider_disabled` / `model_unavailable` | 409 | the pair cannot serve the request |
| `response_truncated` | 422 | output ceiling hit before any content |
| `content_filter` | 422 | the provider's safety filter refused the input or withheld the output; not retriable |
| `insufficient_credits` | 402 | the provider account has no balance; an operator tops it up |
| `rate_limited` | 429 | provider refused; `retry_after_s` when it said so |
| `not_configured` | 503 | no key/binary; `hint.env_var` names the variable |
| `model_not_loaded` | 503 | a local model's weights are not on disk (`deploy/fetch-models.sh`); not retriable |
| `image_too_large` | 413 | an input frame above a local model's pixel cap, refused from the header; not retriable |
| `timeout` | 504 | a local run overran `LOCAL_RUN_TIMEOUT_SECONDS`; retriable, cost stays zero |
| `provider_timeout` | 504 | no answer inside the read timeout |
| `provider_error` / `provider_unavailable` / `access_denied` | 502 | upstream failure |

`log_id` is written before the exception leaves the router and travels on the
exception, so "open this failure in the log" works from every screen. A
failure read back from the log (the run envelope's `error`, a replayed
`client_request_id`) carries the same keys plus `replayed`. MCP tools
get the same facts appended to the message text, since FastMCP hands clients
`str(exception)`.

### Log reads

`GET /api/v1/logs` is cursor-paged by descending id (offset would repeat rows,
because the log grows from the head) and projected to the columns the table
shows — the full row carries the response text and the raw usage block.
Filters: user, status, modality, model, provider, app, channel, since/until,
`with_fallback`, `with_retries`, `unverified_cost`, `cost_mismatch`. `user`,
`model` and `app` match by substring, case-insensitive («ort-bot» finds every
ort-bot-XXXX); `model_id` stays the exact match. `GET /api/v1/logs/{id}`
returns the full row as a `Run`; its attachments carry `kind` and `mime` read
back from the blob ref's extension, so a picture drawn a month ago is a
picture and not a «file» (`views._media_of`).

`GET /api/v1/logs/{id}/neighbors` takes the same filter set and answers
`{newer_id, older_id}` — the rows on either side of the entry *under those
filters*, or null where the list ends. The entry window's ▲ ▼ step through
them, so «следующая» with `status=error` set is the next error. An unknown id
still gets an answer (the row may have been purged while the window was open).

`GET /api/v1/logs/images?cursor=&limit=` — rows that carried a picture in or
out, newest first, under the same filter set as `/logs` (one FastAPI
dependency, `log_filters`, serves all three log reads), one card per row: who asked, the words asked (snapshot
text, else the last user message, cut at 200 characters), and `images[]` with
`side` (request/response), `role`, `ref`, `url` and `thumb_url`. Request
pictures come from the snapshot's attachment list (a ref, or a plain http URL
when the caller pointed at one; a data: URL cut to 200 characters is skipped);
the answer's picture is the row's `response_ref` — only the first response
file is on the row. `total` is null on purpose: the predicate reads the
snapshot column, and counting it scans every request ever logged.

`GET /blobs/{ref}/thumb` — a copy of a stored image no wider than 320 px, JPEG
(PNG when there is transparency), made on demand with OpenCV when the `local`
extra is installed and held in a small in-process cache; without OpenCV, for a
format it cannot read or a picture already that small, the original bytes are
served. Never written to disk: retention and the orphan sweep know one file
per ref. Same immutable cache headers as the original; 404 for a ref that is
not an image.

`GET /api/v1/logs/suggest?field=user|model|provider|app&q=` — distinct values the
log has seen for that column, freshest first, narrowed by `q` (substring).
Feeds the journal's filter dropdowns and as-you-type подсказки; the field goes
into SQL through a closed map, anything else is a 400. The console's day
filter (◀ день ▶) is client-side sugar over since/until: the local day's
bounds travel as UTC strings in the stored `+00:00` shape, because the
comparison is lexicographic.

### Cost reconciliation

`request_logs.provider_cost_usd` holds the sum the provider itself reported
(OpenRouter's `usage.cost`; lifted out of the usage JSON, backfilled by
migration). `cost_mismatch=true` selects rows where it sits more than 2% *and*
more than $0.0001 away from `cost_usd` — excluding sources where the two are
one number by construction (`provider`, `provider_notional`, `amortized`) —
which since 2026-09-19 includes OpenRouter image tasks, booked at `usage.cost`
(see «OpenRouter images endpoint»). The console marks such rows `≠` in the log
table, the inspector prints the
provider figure beside ours, and «Обзор» counts the last week's divergences as
a work-list line. Both pricing gaps found so far (the web-search fee, the
cache rates) had exactly this signature; the point of the filter is that the
next one names itself.

### Adapter parameter declarations

`ProviderAdapter.SUPPORTED_PARAMS` maps task → the `request.params` keys the
adapter reads. The adapter builds its payload from that same tuple, and anything
the caller sent outside it comes back as `ignored_params` on the run: silently
dropping `tools` or `seed` lets a caller pay for a request that ignored half of
what they asked for.

`PASSTHROUGH_PARAMS` is the second declaration: names an adapter forwards as
the caller sent them and the console does not draw (everything in
`SUPPORTED_PARAMS` becomes a form field on «Прогон»). They count as read, so
they are not reported as ignored.

For text, an `openai-compat` connection draws `reasoning_effort` (with `none`,
which switches thinking off), `temperature`, `max_tokens`, `top_p`, `seed` and
`response_format` (a JSON field). An empty field is not sent, so the row's
`default_params` stand; a filled one replaces the same name there.

`RouterRequest.required_params` names the parameters a request cannot do
without. A model whose adapter declares none of the two ways for one of them
is refused in the plan with `unsupported_parameter`, and a substitute on the
fallback ladder that would drop it is left out.

A request that pins a model id and also names a provider means that pair, and
gets it when the caller may use it; otherwise the id is resolved as if no
provider were named.

### The OpenAI-compatible API (54)

`router_mcp/web/openai_api.py`; the reasoning is in
`docs/adr/0013-openai-shaped-door.md`. Base URL `https://<router>/v1`, API key
the project token. The door takes a project token only.

| Route | Answers |
|---|---|
| `GET /v1/models` | `{object: "list", data: [...]}`: the granted, live rows that declare `text-to-text`, `image-to-text`, `text-to-embeddings`, `text-to-image` or `image-to-image`. Each has OpenAI's `id`, `object`, `created`, `owned_by` and the router's `provider`, `model_id`, `display_name`, `tasks`, `context_length` |
| `GET /v1/models/{name}` | one of them; 404 for a name the project does not hold |
| `POST /v1/chat/completions` | a `chat.completion`, or with `stream: true` server-sent `chat.completion.chunk` events closed by `data: [DONE]` |
| `POST /v1/embeddings` | a `list` of `embedding` objects, see below (55) |
| `POST /v1/images/generations`, `POST /v1/images/edits` | `{created, data: [...]}`, see below (56) |
| anything else under `/v1` | 404 `not_found` |

- **A model's name** is the registry id. An id served by two of the project's
  connections is listed as `provider/model` once per connection; that form is
  accepted for any row. A name from the list means the row it is listed for.
  An id with a slash of its own that spells another row's `provider/model` is
  listed in full too, so no name stands for two rows.
- **The request.** `model` and a non-empty `messages` are required. `user`
  becomes `external_user_id` (`anonymous` when absent) and is not forwarded.
  `n` other than 1 is refused. `fallback` is the router's policy, as on
  `/api/v1/chat`. `stream` must be a boolean. Every other field goes to
  `params`. A message with an `image_url` part makes the task
  `image-to-text`, which the row must declare.
- **The conversation.** `openai-compat`, `openrouter` and `deepseek` get
  `messages` as written (`ProviderAdapter.OPENAI_MESSAGES`). Any other adapter
  gets it as plain `{role, content}` text (`plain_text_messages`); a history
  with a picture, a function call or a tool's result is refused for such a
  model with `unsupported_parameter`, `param: "messages"`.
  The journal row has `channel = "api"`, `tool = "v1/chat/completions"`.
- **Parameters an `openai-compat` connection forwards:** `temperature`,
  `max_tokens`, `top_p`, `max_completion_tokens`, `stop`, `seed`,
  `frequency_penalty`, `presence_penalty`, `logit_bias`, `logprobs`,
  `top_logprobs`, `response_format`, `tools`, `tool_choice`,
  `parallel_tool_calls`, `functions`, `function_call`, `reasoning_effort`.
  Other adapters send their own set; the rest is named in
  `x_router.ignored_params`, except the required ones (above).
- **The answer.** `id` is `chatcmpl-mr<log_id>`; headers `x-request-id:
  mr-<log_id>` and `x-router-log-id`. `choices[0].message` is the provider's
  assistant message where the provider is OpenAI-shaped (`tool_calls`,
  `refusal` and the like survive), else `{role, content}`. `finish_reason` is
  normalized to OpenAI's words. `usage` has the three counts and, when known,
  `prompt_tokens_details.cached_tokens` and
  `completion_tokens_details.reasoning_tokens`. `x_router` adds `log_id`,
  `provider`, `model_id`, `cost_usd`, `cost_rub`, `cost_source`, `latency_ms`,
  `fallback {requested, reason}` and `ignored_params`. `model` echoes the
  caller's name unless a fallback substituted another model.
- **A stream.** Chunks of an `openai-compat` connection are relayed as they
  arrive, with `id`, `model`, `object` and `created` rewritten. Any other
  adapter answers whole and the answer is sent as two chunks. The provider is
  always asked for usage; the client gets a closing chunk with `usage` and
  `x_router` (and `choices: []`) only with `stream_options.include_usage`. A
  stream without usage from the provider is booked by an estimate of three
  characters a token and a thousand a picture
  (`usage.raw.estimated_by_router`, `cost_source = 'estimated'`). A refusal
  before the first chunk is an HTTP error with its status; a failure after it,
  or a stream the provider closes without `finish_reason` or `[DONE]`, is an
  `error` event and no `[DONE]`. A client that disconnects does not stop the
  run: it goes on unread, is priced and logged, and is cancelled only after
  300 seconds, so hanging up cannot keep an answer off the project's limit.
  A chunk's `model` is the substitute's id once a fallback has stepped in.
  Responses carry `X-Accel-Buffering: no`.
- **The journal** keeps a bounded copy of `messages` and `params`: a `data:`
  address is named with its length, a long string is cut (to 64 characters
  when it has no spaces), a list at 100 items, each copy at a budget.
- **Errors** are `{"error": {message, type, param, code, router_type, …}}`
  with the fields of the error envelope beside them: `type` is OpenAI's class
  for the status (401 `authentication_error`, 402 `insufficient_quota`, 403
  `permission_error`, 404 `not_found_error`, 400/413/422
  `invalid_request_error`, 409 `conflict_error`, 429 `rate_limit_error`, else
  `api_error`), `code` is the router's code from the table above, `param`
  names the body field when one is at fault. The header `x-should-retry`
  carries `retriable`, so OpenAI's clients do not repeat a refusal.
- **The journal** keeps a `data:` address in a message as its head and length,
  never the bytes, and a parameter above 8000 characters of JSON as its size.
  An answer of function calls is stored as their JSON in the answer's text.

Not served: audio, the Responses API, `/v1/images/variations`, CORS.

### Embeddings (55)

Task `text-to-embeddings`, billed in the `chat` group by prompt tokens. Only
`openai-compat` connections run it (`POST <base>/embeddings`). The vectors
leave through `POST /v1/embeddings` alone; there is no MCP tool, because a
vector is of no use in a model's context.

- **The request.** `model` and `input` are required. `input` is a string, a
  list of strings, a list of token ids or a list of such lists, as OpenAI has
  it, at most 2048 items, and is forwarded as sent. `dimensions` is forwarded
  and required (a model that would drop it is refused). `encoding_format` is
  `float` or `base64` and is served by the router: the provider is always asked
  for `float`. `user` is `external_user_id`. The journal row has
  `tool = "v1/embeddings"`.
- **No substitution.** Vectors of two models cannot be compared, so an answer
  from another model would silently spoil the caller's index. `fallback` other
  than `off` is refused with 400, and so is a request that names no model, on
  every entry point.
- **The answer.** `data[i] = {object: "embedding", index, embedding}` in the
  order of `input`; `usage` has `prompt_tokens` and `total_tokens`; `x_router`
  and the headers are those of a chat answer. An answer with another number of
  vectors than there were inputs is `empty_response`. A server that sends no
  usage is booked by an estimate, as a stream is.
- **The journal** never holds a vector. The answer's text is
  `{"vectors": n, "dimensions": d}`, and so is the text of a `Run` made through
  `/api/v1/runs` or the console. Of the input at most 4000 characters are kept,
  with the number of items: indexing makes thousands of such rows.
- **Which model is one.** A catalog that names its outputs is believed
  (`architecture.output_modalities` with `embeddings`). Most name an id and
  nothing else, and then the id is read: a part of it that is `embed…`, `bge`,
  `gte`, `e5`, `minilm`, `mpnet`, `sbert`, `labse`, `voyage`, and no `rerank`. Such a row
  declares `text-to-embeddings` only, so an unpinned chat can no longer land on
  it. Where the guess is wrong the operator sets the tasks on the model's card:
  `PATCH /api/v1/registry/models/{provider}/{model_id}` with `tasks`, out of
  those the connection's adapter runs. Tasks set by hand
  (`tasks_by_hand: true`) survive every sync; `tasks: []` gives them back to
  the catalog, whose set returns with the next sync.

### Short names of Yandex AI Studio models (58)

Yandex AI Studio names a model by an address with the account's folder in it:
`gpt://<folder>/yandexgpt/latest`, `emb://<folder>/…`. The registry holds the
part after the folder (`yandexgpt/latest`) as `model_id`, and that is the name
in the console, the log, grants, `/v1` and MCP. The whole address is kept in
`registry_models.upstream_id` and is what the `openai-compat` adapter sends.

- An address is `scheme://<20 characters of a folder id>/<rest>`; any other id
  is left as it is.
- A request that names the full address is still answered, by the same row.
- Two addresses of one connection that differ in the hidden part alone keep
  their full names: an id must mean one model.
- Rows stored before are renamed once, at the first start, with their prices,
  grants and log rows. The snapshot of a logged request keeps what was sent.
- A model added by hand under its full address is stored the same way.

### Pictures on /v1 (56)

`POST /v1/images/generations` (JSON) runs `text-to-image`,
`POST /v1/images/edits` (a multipart form) runs `image-to-image`. Any adapter
that has the task serves them.

- **The request.** `model` is required on both, `prompt` on generations (some
  editing models take none). `user` is `external_user_id`, `fallback` is the
  router's (in a form, a policy name or its JSON). `n` is 1 to 10, and above 1
  it is a required parameter: a model that draws one picture refuses instead of
  returning fewer. `stream: true` is refused. The other fields are parameters;
  one the adapter does not read is named in `x_router.ignored_params`.
  `openai-compat` forwards `size`, `quality`, `n`, `background`, `moderation`,
  `output_format`, `output_compression`, `style`, `input_fidelity`.
- **An edit's files.** `image` or `image[]`, repeated, and one `mask`, which
  travels with the role `mask`. Their type is read from the bytes: PNG, JPEG,
  WebP or GIF, anything else is 400. OpenRouter has no mask and receives it as
  one more reference picture.
- **The answer.** `created`, `data[]` and `x_router`; `usage` in OpenAI's
  `input_tokens` / `output_tokens` when the provider counted tokens.
  `response_format` is served by the router and never forwarded. `b64_json` is
  the default. `url` is a signed link that lives `PUBLIC_BLOB_URL_TTL_SECONDS`;
  an installation without public links refuses it before the run. A picture the
  provider gave only as its own link is returned as that link in `url`, in
  either format; the router does not fetch it.
- **The journal** has `tool = "v1/images/generations"` or `"v1/images/edits"`;
  the pictures of both directions are in the blob store, as on the other APIs.

### Web search (normalized `web_search`)

`params.web_search: true` is a normalized boolean, not a passthrough field —
callers never speak a provider's tool vocabulary, and other adapters may honour
the same flag later. OpenRouter (text tasks only) translates it into a ladder:
the `openrouter:web_search` server tool, then the legacy `{"id": "web"}` plugin,
then the request without search. A rung falls through on a *transient*
failure (`ProviderUnavailable`: 429/5xx, also when reported as a top-level
`error` object in a 200 body, timeouts, invalid JSON), and the tool rung
additionally on OpenRouter's 404 «No endpoints found that support tool use» —
the plugin asks nothing of the model, so a model without tools is the plugin's
case, not a failure. `AccessDenied` and every other `ProviderError` (bad key,
rejected prompt, refusal, retired model) propagate — a retry would only mask
which request the provider refused. The journal keeps both sides: the
flag in `request_json.params`, the mode that actually answered in the timeline
(`plan_json`) and in `raw_meta.web_search_mode`
(`server_tool` | `plugin` | `off`), which the MCP `chat` reply also carries as
`web_search_mode` — a degradation is stated, never inferred from an answer that
cites nothing.

Search is billed per call on top of the tokens. The registry stores
`web_search_price` (USD per search; from the catalog's `pricing.web_search`,
synced like every api-sourced price and editable per call, not per million),
the adapter normalizes `usage.server_tool_use_details.web_search_requests`
into `Usage.web_searches`, and accounting adds `web_searches ×
web_search_price` as its own breakdown term. A searched run on a row with no
search rate is marked `estimated` — priced by tokens alone it is understated,
and it must read that way. The plugin mode is billed per *result* and reports
no count; there the provider-reported cost remains the only complete figure.

Three more providers honour the same flag, none with a ladder — either the
switch works or the request fails loudly. codex-oauth (text tasks) puts the
native Responses tool `{"type": "web_search"}` into the payload — the same
tool `codex exec` turns on — reports `web_search_mode: "server_tool"`, and
each `response.web_search_call.*` stream event becomes a timeline step.
codex-cli appends `-c tools.web_search=true` (the `--search` flag lives on
the root command only; `exec` rejects it with exit 2 — checked live).
claude-cli appends `--allowedTools WebSearch` — explicit whitelisting: today
`--dangerously-skip-permissions` already admits the tool, and an unchecked
box stays out of the call rather than forbidding the model to search. The
subscription backends publish no search rate, so no accounting term is added
there: codex-oauth/CLI costs stay estimated or notional as before.

### OpenRouter images endpoint (37)

OpenRouter serves two kinds of image models. Chat-shaped ones (the Gemini
image family) live in `GET /models` and answer on `/chat/completions` — the
path this adapter always had. Pure image models (meta/muse-image, seedream,
gpt-image-*) are listed only in `GET /images/models`, refuse the chat endpoint
with an HTTP 404 that names `/api/v1/images`, and take
`{model, prompt, aspect_ratio, resolution, n, quality, output_format, seed,
input_references[]}`; the answer is `data[].b64_json + media_type` and
`usage.cost`.

The registry row opts in with the `images_api` capability (human-set: these
models are invisible to the catalog sync, so their rows are `manual`). A row
without the mark that hits the distinctive 404 is retried once on `/images` —
the provider's own routing advice, not a retired id; a plain 404 still means
the model is gone. Reference images ride in `input_references` in the same
content-part shape as chat image parts, which is what makes `image-to-image`
(declared by the adapter since this requirement) work: editing, composition,
reference conditioning. App-identity headers (36) apply on this path as on
the chat path. Billing: the answer carries `usage.cost`, and for image tasks
(`text-to-image`, `image-to-image`) on either endpoint the adapter hands it to
accounting as `cost_override_usd`, so the row books the provider's sum with
`cost_source='provider'`. The reason is that these models bill by token (the
prompt and the input photo at one rate, the output image at another), so one
`image_price` per picture cannot fit both drawing and editing: an edit on
gpt-image-2.5 booked $0.005 against the provider's $0.016921 (log 26200). The
registry's `image_price`, entered by hand from a confirmed run, remains the
fallback for an answer without `usage.cost` and the figure the dry run quotes.
Text tasks keep the registry arithmetic: there the per-token rate is real and
the gap against `usage.cost` is the staleness signal reconciliation looks for.

### Decisions: typed questions about a text (40)

A decision model is not a chat model with a stricter prompt. TypeSafe's Jev
(`architecture.modality = "text->decisions"`) takes a *state* — a string, or
a JSON object/array of related context — and a set of named, typed
questions, and answers each with probabilities: `noul` → `{noul: 0.96}`,
`choice` → `{choice, confidence, probabilities}`, `score` →
`{score, confidence, probabilities, legend}`. A question is
`{type, instructions, criteria}`; `criteria` is `{true, false}` (optional)
for `noul`, `option → description` for `choice`, an ordered list of scale
steps for `score`. `/chat/completions` refuses these models with 400 («is a
decisions model … Use the /api/alpha/decisions endpoint instead»); the call
lives under v1 as `POST /systemone` (TypeSafe's own shape, identical answers
and cost — checked live 2026-09-21), which is the path the adapter uses.

The task is `text-to-decisions`: requires text, produces text (the answers
as JSON in `response.text`, and in their own shape in `raw_meta.answers`),
billed in `chat`. The state is `request.text` when it is a string and
`params["state"]` when it is structured (the log then shows its JSON text);
`params["questions"]` is the object or its JSON text, checked for shape in
the adapter before any money moves, because the provider's own 400 is a zod
dump. Pinning a chat row for this task is refused by the router as a task
mismatch, like every other task (30). Entry points: MCP `decide(state |
text, questions, …)`, `POST /api/v1/decide`, and `questions` / `state` as
top-level shorthand on `/runs` (the console sends them inside `params`,
drawn as JSON fields from `SUPPORTED_PARAMS`).

Money: the endpoint prices input tokens and gives the output away
(`pricing.completion = 0`), so the registry arithmetic is exact — 476 input
tokens × $0.042/M = the provider's own `usage.cost` of $0.000019992 — and
stays in force; `usage.cost` is kept as `provider_cost_usd`, the staleness
check, like every text task. The rows are `manual` (the sync cannot see
them: `GET /models` omits the family, `/models/{id}/endpoints` knows it), the
price copied from that endpoints answer. `~typesafe/jev-latest` is
OpenRouter's alias for the newest Jev release (its endpoints list is empty —
it redirects); the dated id that answered comes back as `served_model_id`.

### Models computed on this host (38)

Contract for requirement 38. Reasoning: `docs/adr/0009-local-provider.md`.

The `local` provider (`adapters/local.py`) holds a dictionary of `LocalModel`s:
each has its own inference function, weight files and input fields, and is
seeded into the registry at startup (`service_provider_id='local'`,
`model_id='local/<name>'`). The rule that only `router-client` ever reaches a
model holds: an application gets a local model the way it gets a Replicate one
— a registry row and an assignment.

- **Same path as every provider.** `POST /api/v1/runs` → 202 → poll; the result
  is a blob with `ref` and `url`; the row in `request_logs` and the `usage`
  totals are written as for any run. Attachments arrive as bytes (the blob
  store); the row's `input_map` binds roles onto the model's declared fields
  and a loose attachment binds positionally, exactly as at Replicate. Text is
  optional and, since no local model reads one, lands in `ignored_params` as
  `prompt`. Parameters reach the function only if the row's `extra_params`
  allows them **and** the model declares them; the adapter itself declares none.
- **Price is zero as a fact.** The seed carries `image_price: 0` with
  `price_source_kind='manual'`, so `price_is_unknown` is false, `is_free` is
  true, and a run is `computed` at $0 — «бесплатно», never «нет методики».
- **CPU is shared with the router.** At most `LOCAL_MAX_CONCURRENCY` (2) runs
  compute at once, in a thread pool of that size behind a semaphore; a third
  waits (a «ждём свободный слот» step on its timeline) and the event loop keeps
  answering `chat`. Each session gets `cores // concurrency` threads.
- **Deadline.** `LOCAL_RUN_TIMEOUT_SECONDS` (60) → `timeout`, 504, retriable.
  A thread cannot be killed: the overrun computation finishes on its own and
  holds its slot until it does, so the cap is never exceeded.
- **Weights are an installation matter.** `deploy/fetch-models.sh` downloads
  them into `LOCAL_MODELS_DIR` (`data/models/<model>/…`) and checks pinned
  sha256 hashes; `install.sh` and `deploy.sh` both call it. A missing file
  answers `model_not_loaded`, 503, not retriable — a `NotConfigured` subclass,
  so a fallback policy may still choose a hosted model. `is_configured()` is
  "the runtime libraries are importable" (`pip install -e '.[local]'`: CPU
  `onnxruntime`, `opencv-python-headless`, `numpy` — no CUDA); the weights are
  checked per model at run time.
- **Registry rows have a `description`** (new column, patchable, in
  `model_to_dict` and the console card): what a model cannot do is not in any
  catalog, and the applications that let a user pick a model show it.

**`local/uvdoc`** (`adapters/local_uvdoc.py`; UVDoc, Verhoeven–Magne–
Sorkine-Hornung, SIGGRAPH Asia 2023, Apache-2.0; weights: the grid-output ONNX
export `fredcallagan/uvdoc-grid-onnx`, 31.8 MB in two files). Task
`image-to-image`, `input_map {"image": "image"}`, no parameters. The network
sees an RGB 720×496 copy in [0, 1] and predicts a 2×45×31 inverse map in
[-1, 1]; the map is stretched bilinearly to the output size with the grid's
corners pinned to the image corners (as in the authors' code), converted to
pixel coordinates of the full-resolution original and applied with
`cv2.remap` (linear, border replicated) in horizontal bands so the two
coordinate maps never exist at full size. Output size equals input size; JPEG
in → JPEG quality 92, PNG in → PNG, anything else → PNG; no EXIF is written
(orientation is applied on decode). Above 50 megapixels the run is refused
from the file header as `image_too_large` (413, not retriable) before a pixel
is decoded. Limits, stated in the row's description: one sheet in frame with
its edges at least partly visible; a two-page spread, a stack, a sheet cropped
on three sides — unpredictable; lighting, shadows and focus are untouched; and — measured, not assumed — with
**no document in frame the model still finds one**: a landscape photo came back
as an arbitrarily cropped, stretched frame (grid deviation 0.10 against
0.03–0.06 on real pages), so a caller must check that a document is in the shot
rather than rely on the model to leave a non-document alone.
`scripts/uvdoc_smoke.py` runs the model on photographs with per-stage timings.

### Response files

Blobs render inline only for raster pictures (`image/png`, `jpeg`, `webp`,
`gif`) and `audio/*`; everything else, SVG included, is
`Content-Disposition: attachment`, and `/thumb` answers 404 for it. Every blob
carries `Content-Security-Policy: sandbox; default-src 'none'; …`: a project
can upload a file, the operator opens it from «Картинки», and a file that
rendered as a document of the console's origin would run with the operator's
session. Always `X-Content-Type-Options: nosniff`,
immutable long cache (the ref is generated per payload) and byte-range support
so an audio player can seek.

### Request files a provider has to fetch (required config)

An adapter declares `inline_file_limit_bytes` when it takes file inputs by URL
above some inline cap — Replicate's is 256 KB (`DATA_URI_LIMIT`). Above it the
file must be reachable from outside, which needs **both** `PUBLIC_BLOB_BASE_URL`
and `PUBLIC_BLOB_SIGNING_KEY`: no key, no link is ever issued, so a base URL on
its own delivers nothing.

Unset, this is silent until the first real request from a phone (2–5 MB), long
after the key and the model are in place. So the installation says so itself,
in the three places an operator is already looking:

- `GET /api/v1/capabilities` — the provider's own `warnings[]`, and «Подключения»
  reads «настроен наполовину» rather than «рабочий»;
- `GET /api/v1/health/summary` — one line in `work`, per affected provider;
- `POST /api/v1/plan` — `warnings[]`, for the provider that would actually be
  called and only for a task whose signature carries a file. A clean plan for a
  request that cannot deliver its file is a confident wrong answer, and the dry
  run exists to say «сработает ли».

`deploy/DEPLOY.md` and `.env.example` state both variables as required whenever
Replicate is enabled.

## Console contract (21–23)

Wave 1 of `docs/UI_CONCEPT_v2.md`.

### Capabilities

`GET /api/v1/capabilities` answers with `providers`, `params`, `server`,
`labels` and a `schema_version`. `params` is keyed modality → provider and comes
from `ProviderAdapter.SUPPORTED_PARAMS` (see the ADR-0001 addendum), with
per-provider `model_overrides` for what a pair cannot express. `server` lists
what the caller cannot change — timeouts, retries, allowed cwd roots — as
derived facts plus the *name* of the environment variable, never a value or a
path. `labels` is the glossary from `web/labels.py`: one word per concept, in
one file, each with the visible explanation that belongs under a control rather
than in a tooltip.

### Dry run

`POST /api/v1/plan` returns the requested pair, the problem with it if any, the
policy in words, the candidate ladder with a verdict and a reason per model, the
pair that would be called, a cost estimate that states its assumption, and
`warnings[]`. Two invariants: it never reaches the network
(`RegistryService.get_models` grew `allow_sync=False`), and it answers 200 even
when nothing can run, because "почему запрос не ушёл" is the case the screen
exists for.

The estimate applies the same precedence a finished run does
(`accounting.cost.billing_unit`, shared with `compute_cost`): a per-unit rate for
the group wins, and `compute_price_per_second` is what is left when the group has
none. Replicate hosts image models and bills the seconds its hardware ran, so
reading `image_price` alone made the dry run answer «ставки нет» about a run the
log then charged for — a screen contradicting the outcome is worse than either
answer on its own.

### Registry edits

`GET /api/v1/registry/tree` builds the picker cascade (provider → vendor →
family → variant, with counts and prices) server-side; splitting `model_id` in
the browser guesses at a structure the database stores in its own column.

`GET /api/v1/registry/models?task=…&state=active` is also the *client-facing*
model list, not just the console's: an external caller (agentish) reads it to
offer per-task model choice to its users, behind the same gate as the rest of
`/api/v1/*`. The row shape it relies on: `model_provider`, `model_id`,
`display_name`, `tasks`, `tier`, the price columns plus `price_source_kind` /
`price_is_unknown`, `extra_params` (the knobs a client may show), and
`input_map` — whose *keys* are the attachment roles the model expects, which is
how a client knows to collect a mask or a second photo. Keys of `model_to_dict`
are therefore a contract; `tests/test_web_views.py` already fails on drift.

`PATCH /api/v1/registry/models/{provider}/{model_id}` writes only the columns it
is given, out of a closed set that excludes the pair, `source`, `is_active` and
the catalog dates. Prices arrive as USD per million and are stored per token.
Concurrency is guarded by a `revision` counter, not by `updated_at`: a
second-resolution timestamp cannot tell two edits inside one second apart.

`input_map` and `extra_params` are patchable and, like `confirmed_at`, are never
written by a catalog sync: only a human knows that `garm_img` is the garment or
that this upscaler's `scale` is worth exposing, and the empty defaults would
erase that on every refresh. The model card draws one field per role for rows
that declare an `image-to-*` task and one text field for the parameter
allowlist; `{}` and `[]` clear them.

`extra_params` is a per-model allowlist of parameter names, merged with the
adapter's `SUPPORTED_PARAMS` for that row alone (`adapters/base.merge_params`).
It is not a passthrough and does not widen the gate: a name the model's own
schema has no property for is still dropped and reported, and the value is still
held against that property's enum and range before anything is sent. It counts
as declared for `ignored_params`, so the run that honoured it does not also warn
that it ignored it, and `GET /api/v1/registry/tree` carries it on the variant so
the «Прогон» form can draw a field the pair-level matrix cannot know about.
Adding an upscaler is then a registry edit, not an adapter change.

`provider_routing` (OpenRouter rows only) is OpenRouter's `provider` routing
object, sent as-is with every chat request to that model, e.g.
`{"only": ["gmicloud/fp8", "novita/fp8"]}`. OpenRouter otherwise spreads a
model across every host serving it at each host's own price, while its catalog
shows only the cheapest, so an unpinned row can run well under the charge. The
PATCH accepts `only`, `order`, `ignore`, `quantizations` (string lists),
`allow_fallbacks`, `require_parameters` (booleans), `sort`, `data_collection`
(strings) and refuses any other key, since OpenRouter ignores unknown keys
silently. Human-only like `input_map`; `{}` clears it. The host OpenRouter
picked is recorded in the run timeline as an `upstream` step («хост: Novita»).
A pinned row is priced by hand at the dearest pinned host.

Pinned hosts are checked against the provider's live list. OpenRouter drops a
host from a model without notice while the catalog goes on listing the model,
so after every catalog sync (and on a PATCH that sets `provider_routing`) the
registry asks `GET /models/{id}/endpoints` for each active row whose routing
names hosts in `only` or `order` and compares. A pinned name matches a live
`tag` exactly («novita/fp8») or as its bare slug («novita»), case-insensitive;
`novita/fp4` does not match a listed `novita/fp8`. The finding is kept in
memory per row: `pinned`, `missing`, `left` (the hosts of `only` still served,
null when the row has no `only`), `only_total`, `checked_at`. A failed fetch
or an answer without an endpoint list keeps the previous finding. Where it
shows:

- `GET /api/v1/registry/models` and the PATCH answer carry it as
  `routing_check` on a pinned row that was checked; the model card prints the
  missing hosts and what is left above the «Хосты OpenRouter» field. Not part
  of `list_models` or the project API.
- `GET /api/v1/health/summary` adds one `work` line per row with a missing
  host, linked to `/models`.
- The notifier sends one message when a host first goes missing (code
  `pinned_hosts_gone`, see Notifications). A list that is still short at the
  next sync sends nothing; another host leaving sends again. An edit in the
  console is checked silently. The state is rebuilt by the first sync after a
  start, so a restart with a broken pin repeats the message once.

Price protection is keyed on the origin of the **price**, not of the row. A
number a human vouched for (`price_source_kind` of `manual` or `page`) survives
synchronisation while the row stays a catalog row and keeps receiving name,
context and modality updates. `revert_price` hands it back to the catalog.

### Screens

Seven: Обзор · Прогон · Модели · Журнал · Расход · Картинки · Подключения.
Filters, search, page, sorting, the selected row, the active tab and `?log=`
live in the address; the live tail, collapsed nodes, the prompt draft and the
theme do not. «Обзор» carries, above the recent errors, an «Оповещения» card:
channels or «выключены», the mute lists, the counters and the fate of the last
five failures, and «Отправить пробное» (see Notifications (39)). Under the
work list it carries «Версия и обновление»: the commit that runs, the result
of the last check with the incoming commits, «Проверить обновления» and
«Обновить и перезапустить», and the steps of an update while it goes and
after (see Update from the console (53)).

Both themes, light and dark, come from `css/tokens.css`, the only place a
colour is written. The button in the header goes round «как в системе» (the
default), «светлая», «тёмная»; the choice stays in the browser. The page an
applicant sees has no script and follows the system.

Tasks are drawn as icons, what goes in, an arrow, what comes out, one group
per result (`core/tasks.js`); the identifiers are in the tooltip and in hidden
text. The applicant's page names them in words.

«Синхронизировать каталоги» answers right under the button, above the table:
servers that did not reply, then what changed by provider, then one line each
for providers without a key and without a list. A connection is added and
edited in a window over the table. Rarely used settings of a model card are
folded, open when they hold a value.

The «Прогон» form is generated from capabilities, so a field is present exactly
when the adapter behind the chosen pair reads it. Model choice has two modes
(Авто with the server's reason line, and Выбрать самому with the server-built
cascade plus a `model_id` field that reports found / retired / provider-off as
it is typed). Fallback is one select in plain words, with `max_steps` under
"ещё настройки". The plan is recomputed 300 ms after any discrete change, and
the send button carries the estimate.

«Модели» carries the registry table, the price card (unit inside the field, the
previous value underneath, an order-of-magnitude jump confirmed out loud) and the
«Спросить поставщика» block: a provider select, the live catalog with per-row
adoption, and «Свернуть до подтверждённых». The card says whether anything ever
answered on the model.

«Журнал» filters by user (substring, with as-you-type подсказки from
`/logs/suggest`), provider, model (substring, datalist), status, task, group,
channel and day (◀ ▶ page by local days; empty date is all days). The table
shows the provider column before the model, tokens split into four columns
(Промпт / Кэш / Ответ / Рассужд.; a row billed by seconds, characters or
images shows its measure in the first of them), and «Запрос» shows the words
that were asked — when `request_text` holds a message list, the cell extracts
the last user message and the JSON stays in the tooltip. The journal opens
straight on the rows: there is no tab in front of them.

An entry opens in a window over the table (a native `<dialog>`; `?log=` in the
address opens it on load, Esc, «Закрыть» and a click on the backdrop close it
and take `log` out of the address). The head is ▲ · «Запись #N» · ▼: the arrows
and the ↑ ↓ keys step to the neighbouring rows under the page's filters
(`/logs/{id}/neighbors`), the button at the end of the list is disabled and
says so. Under the head, every picture the run carried as a strip of
thumbnails labelled with its side (запрос / ответ, plus the role when there
was one), each opening full size in a new tab.

«Расход» is a screen of its own (`/spend`): the same rows as money, with the
period and grouping in the address (`?period=7|30|1|all&group_by=`). It keeps
the token total and splits the same four kinds into their own columns. The
old `/logs?tab=spend` redirects to it (301).

«Картинки» (`/images`) is every picture the log carried, newest first, one card
per picture: the thumbnail (full size in a new tab), the entry number as a
link into the journal's entry window, the side chip, the time, the user label
and model, and the words that were asked. The next page loads as the bottom
comes into view (IntersectionObserver, with an «Ещё» button as the fallback),
and the counter says when the log is out of pictures. The journal's filter
row sits above the grid — user, provider, model, app, status, task, channel,
day — minus the billing group (the task already tells drawn from edited) and
the money and routing checkboxes, which say nothing about a picture. Any
change restarts the feed from the head, and the choice lives in the address.
Both screens mount the row from one component
(`static/js/components/log-filters.js`): the set of boxes is whatever the
template carries, the wiring (подсказки, day pager, glossary lists, restore
from the address) is written once.

One inspector component serves «Прогон» and «Журнал», over the single `Run`
envelope, with five tabs — Запрос, Ответ, Шаги, JSON, Сырьё. «Ответ» opens
first; «Запрос» carries the prompt, the message history with roles, the
attachment (a picture is shown, not only linked) and the routing ask, and the
JSON tab has a block per side. Its timeline has two levels: provider attempts,
and the HTTP retries inside each one with the wait the provider asked for.

Frontend stack: native ES modules, no htmx, no Alpine, no build step — see
ADR-0005, which supersedes §18 of the concept.

## Accounting and operations (24–26)

Wave 2 of `docs/UI_CONCEPT_v2.md`.

### Money

`Usage` has one documented contract that every adapter normalizes to:
`prompt_tokens` is the whole prompt *including* cache, and
`cache_read_tokens` / `cache_write_tokens` are the parts of it that were.
Providers disagree — DeepSeek and the OpenAI-shaped APIs count cache inside the
prompt total, Anthropic reports it alongside — so the adapter does the adding
and accounting has one rule.

`compute_cost` returns the sum by its terms, each with its own rate, and a
`cost_source` that distinguishes:

| Source | Meaning |
|---|---|
| `computed` | every rate behind the number is confirmed |
| `estimated` | some rate is a guess — including a cache rate we had to assume |
| `provider` | the provider named the sum and charged it |
| `provider_notional` | the provider named the sum, a subscription paid for it, no money moved |
| `unpriced` | the request consumed something no rate covers. Not zero: zero is a claim |
| `amortized` | spread across a subscription pool |
| `rent` | the provider is paid by the month; the month is divided, not the request |
| `cost_unknown` | a read timeout: probably executed and billed, never reported |

Since wave D of ADR-0011 the sum is counted in the provider's currency and then
stated in both dollars and roubles (`settle`), and `provider` also covers a
reported sum multiplied by a row's own `cost_factor`. See «Roubles and the
monthly limit».

A zero somebody confirmed (a `:free` model) is a price. A zero nobody filled in
is a gap — `price_is_unknown` and `is_free` turn on price provenance, not on the
digits, which is what kept three of the five modalities billing at nothing.

`GET /api/v1/usage` groups by user, model, provider, channel or day and returns
the totals split along those lines, with `is_lower_bound` set whenever the
selection contains unpriced or timed-out requests. CSV export keeps the columns
separate.

### Operations

`GET /api/v1/health/summary` (behind the gate) carries uptime, disk usage,
provider state, registry counts, the last 24 hours and a work list where every
line links to where it is fixed. `POST /api/v1/providers/{id}/probe` answers
whether a key still works — `configured` only sees that one is present — and
caches for ten minutes.

`GET /api/v1/mcp/summary` lists the tools with their schemas joined to what the
log saw: calls, errors and p50 per tool, and the clients that made them. Tools
the log knows and the build no longer exposes are reported separately. There is
no sessions screen: ADR-0003 makes the server stateless, so it would be empty by
construction.

### Update from the console (53)

An operator updates the installation from «Обзор», card «Версия и обновление».
The target is always the head of the installation's own branch on `origin`
(`SELF_UPDATE_BRANCH`, default `main`): the request names no address, no
branch and no command, only the commit the operator saw.

**Who does the work.** A separate process, the runner
(`python -m router_mcp.selfupdate --request <file>`), and never the web
process: the web process only writes `data/update/request.json` and reads
`data/update/state.json`. `SELF_UPDATE` says how the runner is started:

| Value | The runner is started by | For |
|---|---|---|
| `auto` (default) | the web process, detached, in a session of its own | a daemon of launchd: the process may write its own checkout and is a child of process 1, so something starts it again. Under systemd (`needs_unit`), over a read-only checkout (`read_only`) or started from a shell (`no_supervisor`) it resolves to «unavailable» and says why |
| `direct` | the same | the operator's word that a supervisor restarts the service, where `auto` cannot see one |
| `request` | the host: a systemd path unit that watches the request file (`deploy/model-router-mcp-update.path` and `.service`, installed by `deploy/install.sh`) | the hardened unit, whose process cannot write the code and whose children die with it |
| `off` | nobody | the card only shows the commit that runs |

Without `git`, or when the code is not a checkout, the feature is off whatever
the setting says. `SELF_UPDATE_BRANCH` and `SELF_UPDATE_EXTRAS` are checked at
the start of the service (they end up on command lines); a value that is not a
branch name or a list of extras stops the start.

The request file is written by the less trusted side (under the hardened unit
the web process cannot write the code, the runner can). So the runner takes
from it a commit id, the process to stop and the port to ask, and nothing
else; it follows no link in `data/update` (the lock is opened without
truncation and with `O_NOFOLLOW`, the state is written to a fresh file and
renamed, a directory that is a link is refused); and the process to stop must
be the one in `data/update/router.pid`, which the service writes as the first
thing it does at a start.

One runner works at a time, under a lock on `data/update/lock`; a second one
waits. That lock, not a process id, is how the service knows a runner is at
work. A request written while another is being answered is answered by the
same runner afterwards. While a request is unanswered and younger than thirty
seconds the two POST routes answer 409; older than that it is reported as
`stuck` and no longer holds anything.

**Check** (`POST /api/v1/update/check`). The runner fetches the branch and
records: the commit on disk, the remote head, how many commits behind and
ahead, the incoming commits (short id, subject, time; fifty at most), whether
`pyproject.toml` or `deploy/fetch-models.sh` changes, and what blocks an
update: `dirty` (tracked files edited in place), `diverged` (local commits the
remote does not have), `other_branch`. The handler waits up to twenty seconds
for the runner and answers with the state either way.

**Update** (`POST /api/v1/update`, body `{"to": "<40 hex>"}`, answers 202).
Refused with 409 unless the last check found exactly that commit as the remote
head, at least one commit behind and nothing blocking, and no update is under
way, and unless the checkout is at the commit that runs. Before the request
is written the database is copied to
`<db>.before-update-<short commit>-<UTC time>` (the three newest are kept).
The runner then:

1. fetches again and refuses if the remote head is no longer the commit asked
   for (`target_moved`) or a blocker appeared;
2. fast-forwards the checkout (`git merge --ff-only`), nothing else: a local
   edit is never discarded;
3. reinstalls the package when `pyproject.toml` changed (`pip` of the
   environment, else `uv`; extras from `SELF_UPDATE_EXTRAS`, default
   `anthropic,local`), and runs `deploy/fetch-models.sh` when that file
   changed (its failure is a warning);
4. imports the application with the new code. Whatever goes wrong up to and
   including this step, a signal to the runner and an error of its own
   included (`interrupted`, `runner_error`), the checkout goes back to the
   old commit and the running process is left alone;
5. ends the running process (SIGTERM, SIGKILL after 45 s) and waits for the
   supervisor's new one to answer `/health` (two minutes);
6. if it does not: puts the old commit back, ends the process that started
   on the new code (known by the process-id file even when it never came up)
   and waits for the one after it. The outcome is then `rolled_back`, or
   `failed` when the service does not answer on the old code either.

Dependencies and the database are not rolled back; the state names the copy
of the database. Runs in flight are interrupted like at any restart (27); the
card says how many there are before the operator confirms.

**State** (`GET /api/v1/update`): `mode` (`direct`, `request`, `off`) and
`reason` when off; `running` (the commit this process started on), `disk` (the
commit the checkout is at now) and `started_at`; `check` and `update` as the
runner wrote them (`update.status`: `running`, `restarting`, `ok`, `failed`,
`rolled_back`; `steps` with a code and a time each; `error` with a code and
the tool's own text); `pending` when a request has not been picked up yet;
`busy`; `restart_needed` when `disk` is not `running` (nothing is offered
until the service is restarted); `can_update` and `blockers`. A check that saw
another checkout than the present one is not shown. After an update, and
after one that was put back, the runner writes a fresh check without asking
the remote. Codes, not sentences: the console words them.

An update whose runner stopped without finishing is given its outcome by the
service, from the facts: `ok` when the checkout is at the target and so is the
process that looks; `failed` with `interrupted_on_new_code` when the target is
on disk under a process that runs something else; `failed` with `interrupted`
otherwise. The console follows the request it sent by its id, so the outcome
of an earlier update is never shown as this one's.

All three routes are for the operator's session only. The service does not
check for updates by itself and tells nobody when one exists.

### Notifications (39)

A run that fails reaches the operator without the operator watching the log.
The router hands every failure that closes a run's own row (not an attempt a
fallback recovered from, not a cancellation) to `notify.Notifier.failed`,
which never raises and never makes the request wait: delivery runs as a task
of its own, and a channel error is logged and counted, not thrown.

Channels come from `.env` and are on only when fully configured: Telegram
(`NOTIFY_TELEGRAM_BOT_TOKEN` + `NOTIFY_TELEGRAM_CHAT_IDS`, comma separated,
plain Bot API `sendMessage` in HTML parse mode with the first line bold and
everything escaped) and e-mail (`NOTIFY_EMAIL_TO` + `NOTIFY_SMTP_HOST`, plus
port/user/password/STARTTLS/from; stdlib `smtplib` in a worker thread; after
STARTTLS the server's certificate and name are verified before the password is
sent, a private authority goes through `SSL_CERT_FILE`). No
channel configured means nothing is ever sent; the console says so.

Three filters stand between a failure and a message, in this order:

1. `NOTIFY_MUTE_CODES` — error codes that stay in the log. The default is
   `content_filter,response_truncated,bad_request,image_too_large`: failures
   that belong to the request, not to the service. `insufficient_credits` is
   deliberately not muted — it is what the channel is for.
2. `NOTIFY_MUTE_APPS` / `NOTIFY_MUTE_USERS` — `request_logs.app` values and
   caller labels whose failures are not news (a test bench).
3. One message per (code, provider, model) per `NOTIFY_COOLDOWN_SECONDS`
   (default 600). Repeats inside the window are counted; the count rides on
   the next message («Ещё N таких за последние 10 мин»).

The message: `⛔ <SELF_APP_NAME>: <code>`, then provider · model · task, then
приложение · метка · канал, then `HTTP <status> · <Type>: <message>`, then
`Запись #<id>: <SELF_APP_URL>/logs?log=<id>`. The e-mail subject is
`[<name>] <code> · provider · model · task`.

A second kind of message is not about a run: `⚠️ <SELF_APP_NAME>:
pinned_hosts_gone`, then provider · model, the hosts the provider no longer
lists, how many hosts of `only` still serve («работает 1 из 4», or that none
is left and requests will not pass) and a link to `/models`. It honours
`NOTIFY_MUTE_CODES` (code `pinned_hosts_gone`); the app and label filters and
the cooldown do not apply, the registry reports a host once. In `recent` it
has `log_id: null`.

`GET /api/v1/notifications` returns the channels, the three mute lists, the
window, counters since start (sent / muted / throttled / failed) and the last
twenty failures with what became of each (`sent`, `muted_code`, `muted_app`,
`muted_user`, `no_channels`, `throttled`, `failed` + the channel's error text).
`POST /api/v1/notifications/test` sends a test message naming the channels
and the filters and answers per-channel results (200 even when a channel
failed; 503 `not_configured` when there is no channel). «Обзор» shows all of
it in a card above the recent errors, with the test button.

## Runs and retention (27–29)

Wave 3 of `docs/UI_CONCEPT_v2.md`.

### A run

`POST /api/v1/runs` accepts a request of any modality and answers 202 with a
`run_id`; the console polls `GET /api/v1/runs/{id}` once a second and
`DELETE`s it to cancel. No streaming: polling survives a closed tab, needs
nothing from nginx and cannot collide with the streamable-HTTP session manager
in the same process (concept §10.5, ADR-0003).

The registry is in-process and is a view of what *this* process is doing. The
durable record is `request_logs`, and the two halves of a row are now written at
two different times:

| Moment | Row |
|---|---|
| run accepted | inserted with `status='running'`, `cost_source='cost_unknown'` |
| run finished | same row updated with the outcome, usage, cost and timeline |
| terminal failure | same row updated to `error` |
| attempt failure a fallback recovered from | a row of its own, as before |
| operator cancelled | same row updated to `cancelled`, cost stays unknown |
| service restarted mid-run | `interrupt_live_logs()` on startup → `interrupted` |

Two consequences worth stating. The log is ordered by when a request *started*,
so a recovered attempt failure sorts after the run that recovered from it. And a
cancelled or interrupted run never records a cost of zero: the provider may have
executed and billed the work, and zero is a claim.

`client_request_id` is the idempotency key — looked up in the registry first and
then in the log, so it still holds after a restart or an eviction. A repeated
key answers with the stored outcome: the result envelope for a run that
succeeded, and for one that failed the *original* error — `code`, `type`,
`provider`, `model_id`, `provider_status`, `retriable` rebuilt from the row by
`views.error_from_log` (the code from `error_code`; on rows older than that
column, from the class name at the head of `error_message`) — with
`replayed: true` added. There is no `replayed` code: a client that branches on
`content_filter` must see it on the second submit as on the first. `batch_id`
groups the N runs one operator action fanned out into; it is a log filter too.
Concurrency is capped by `MAX_CONCURRENT_RUNS` (3): one SQLite connection behind
one write lock serves the whole service.

### Progress

Adapters report through a ContextVar sink (`domain/progress.py`), the same
mechanism as the HTTP retry trace and for the same reason: `generate()` is one
signature shared by eight adapters, and threading a progress argument through
all of them would change every adapter to serve one. Emitting with no sink
installed is a no-op, so an MCP tool call is unaffected.

The CLI adapters read stdout line by line (`run_subprocess(on_line=…)`), which
is what makes a long run legible while it runs. claude uses
`--output-format stream-json --verbose`; the single-object format is still
parsed, so an older CLI or a `CLAUDE_COMMAND` carrying `--output-format json`
keeps working. Cancelling kills the subprocess.

The timeline is stored in `plan_json` for successful runs as well as failed
ones, capped at 500 steps with the truncation stated in the list itself.

### Retention

`LOG_RETENTION_DAYS` and `BLOB_RETENTION_DAYS` are separate because they cost
different things: the rows are small and are the only record of spend, the files
are almost all of the bytes. Both default to 0 — keep forever, the behaviour
before the policy existed. `GET /api/v1/retention` previews,
`POST /api/v1/retention/purge` applies, and a nightly sweep does the same when
either lifetime is set. Files go before the rows that name them: the reverse
order would leave bytes nothing points at.

## Project structure

```
router_mcp/
  config.py            pydantic-settings Settings
  app.py               build_app(): FastAPI + FastMCP mount + lifespan
  main.py              uvicorn entrypoint (module-level `app`)
  bootstrap.py         build_core(): wires DB, adapters, registry, router
  runtime.py           process-wide AppCore handle for MCP tools
  logging_config.py
  domain/              modality, messages, errors, progress, stream (pure types and
                       the ContextVar sink work in flight reports through)
  providers.py         ProviderRows: adapters of providers that are rows (44)
  adapters/            base (ABC + RetryClientMixin), _subprocess (CLI helper),
                       openrouter, replicate, deepseek, claude_api, codex_oauth, deepgram,
                       elevenlabs, yandex (SpeechKit TTS v3), codex_cli, claude_cli,
                       local (models computed in-process: pool + semaphore +
                       deadline), local_uvdoc (page unwarping, ONNX/OpenCV)
  registry/            models (RegistryModel), service (per-provider catalog sync)
  routing/router.py    ModelRouter.resolve + dispatch
  routing/queue.py     the cap and the line in front of a provider
  accounting/          cost (compute_cost, factors, settle: one run in two
                       currencies), fx (the daily USD/RUB rate: Central Bank
                       feed, manual value)
  projects/            service (projects, tokens, the grant), invites (one-time
                       links, the application, the thread, approval), limits
                       (the month's spend against `limit_rub`, thresholds),
                       reports (the daily or weekly summary letter),
                       requests (what a project asks for), letters (mail to
                       projects and applicants)
  storage/database.py  aiosqlite schema + CRUD + logging + usage; projects and
                       invites are mixins beside it
  blobs/store.py       on-disk blob store
  mcp_server/          tools (FastMCP), serialize
  selfupdate/          runner (the separate process: fetch, fast-forward,
                       import check, restart, put back), service (what the web
                       process keeps: mode, request file, state) — ADR-0012
  notify/              service (Notifier: mute lists, cooldown, wording),
                       telegram (Bot API), email (smtplib) — failures reach the operator
  web/                 api (JSON, mounted at /api/v1 and /api), openai_api (the
                       OpenAI-compatible API at /v1), views (Run and error
                       envelopes), capabilities (matrix from adapters),
                       labels (the glossary), health (summary + key probes),
                       mcp_summary (tool inventory), runs (the in-process run
                       registry), retention (lifetimes, preview, purge),
                       discovery (what a caller without a token is told),
                       invites (both sides of an invitation over HTTP),
                       brake (wrong tries per address),
                       pages (Jinja2 frames), templates/,
                       static/{app.css, css/tokens.css,
                       js/core/{api,dom,format,state,keys,runs}.js,
                       js/components/{json-view,inspector,timeline}.js,
                       js/pages/{run,models,logs,spend,images,overview,connections}.js},
                       thumbs (previews of stored images, on demand)
scripts/               uvdoc_smoke.py (local UVDoc on photographs, with timings)
deploy/                install.sh, deploy.sh, fetch-models.sh (local model weights,
                       sha256-pinned), the unit, the nginx template, DEPLOY.md
tests/                 conftest (one app per session), test_smoke (chain),
                       test_web (app), test_web_views (envelope parity),
                       test_api_filters (log filters/cursor), test_log_gallery
                       (pictures feed, neighbours, thumbnails), test_blobs
                       (file-serving headers), test_escaping (no innerHTML),
                       test_capabilities (matrix matches the adapters),
                       test_plan (dry run stays offline), test_registry_patch
                       (partial edit, price survives sync), test_accounting
                       (a gap is not a zero), test_spend (kinds of money stay
                       apart), test_health_mcp (summary, probe, inventory),
                       test_pages_js (page modules against a stub DOM, skipped
                       without node), test_acceptance (§20 in a real browser,
                       skipped without playwright),
                       test_modalities, test_adapters_parse, test_cli,
                       test_fallback, test_registry_sync, test_auth,
                       test_adapters_local (slots, deadline, roles, zero price
                       with a stand-in model), test_local_uvdoc (header cap,
                       remap geometry; the model when weights are installed),
                       test_local_runs (blobs → runs → blob → usage over HTTP);
                       js/ (DOM stub + API fixtures), mcp_probe.py (manual)
```

Frontend rule: templates are markup only; behaviour lives in native ES modules
under `static/js/`, pages get their module from `page_script`, and static links
carry `?v=<app version>` so a restart cannot leave an old client talking to a
new API.

## Testing the console

Two harnesses, because a browser is not always available and a stub cannot see
everything.

- `tests/js/` runs each page module against a hand-written DOM stub with real
  API fixtures under node. It catches mistyped element ids, handlers bound to
  missing nodes, and pages reading fields the API does not send. Skipped when
  node is absent — the production host has none.
- `tests/test_acceptance.py` drives Chromium through the twelve acceptance
  points of §20 against a uvicorn in its own subprocess (the session manager
  runs once per process, and the rest of the suite already has an app in this
  one). Install with `pip install -e ".[e2e]" && playwright install chromium`;
  skipped when playwright is missing.

## Deployment

- Local dev: `uvicorn router_mcp.main:app --host $HOST --port $PORT` (or `python -m router_mcp.main`).
- Production (this host): runs as systemd service `model-router-mcp.service` under a
  dedicated user `modelrouter`, from `/opt/model-router-mcp`, bound to `127.0.0.1:8088`,
  behind nginx + TLS on a subdomain. `Restart=always`; updates via `deploy/deploy.sh`,
  or from the console once `deploy/install.sh` has installed the update units
  and `.env` says `SELF_UPDATE=request` (see Update from the console (53)).
  Full runbook: `deploy/DEPLOY.md`. Artifacts: `deploy/model-router-mcp.service`,
  `deploy/install.sh`, `deploy/deploy.sh`, `deploy/nginx-model-router.conf`.
- The nginx template bounds what one client address may ask before the
  application sees it: `mr_calls` (20 r/s, burst 60) on `/mcp` and `/api/`,
  `mr_doors` (1 r/s, burst 10) on `/login`, `/invite/*` and `/api/v1/invite/*`,
  and 40 connections at once; over the limit nginx answers 429. On the paths
  programs call (`/mcp`, `/api/`) that answer is the error envelope with the
  code `too_many_requests` and `Retry-After: 1`, written in the template; the
  sign-in page and the invitation page get nginx's plain page. Invitation
  paths take a body of 64 KB. `/blobs/` has a counter of its own, `mr_files`
  (50 r/s, burst 200), and `mr_file_conns` (200) instead of the 40 connections:
  over HTTP/2 a page of previews is 40 connections by itself, and before
  2026-12-23 the console's own «Картинки» was answered 429. Elsewhere a body may be 50 MB whether or not the
  caller has access: nginx cannot tell a real token from a made-up one, so
  the limits are what bounds it. Addresses that share an origin share the
  numbers; they are meant to be raised if honest traffic meets a 429.
- Secrets/config live in `.env` (see `.env.example`); never committed.
- Runtime data (`data/router.db`, `data/blobs/`, `data/models/`) and `logs/` are gitignored.
- Local model weights: `deploy/fetch-models.sh` (called by `install.sh` and
  `deploy.sh`) downloads them into `LOCAL_MODELS_DIR` and verifies pinned
  sha256 hashes; the runtime libraries are the `local` extra
  (`pip install -e '.[anthropic,local]'`, as the scripts do).
- Endpoints: `GET /health` (open, status only); `/mcp` (Streamable HTTP, requires
  `Authorization: Bearer <project token>`, enforced by a pure-ASGI middleware);
  web console `/`, `/registry`, `/logs` (guarded by the app's login page, see
  «Console login»).

## Current state

- ✅ Phases 0–4 + deploy wrapper complete and tested: OpenRouter chat, image
  (Codex), STT (Deepgram), TTS (ElevenLabs), direct DeepSeek + Claude API, and
  CLI engines (`codex`/`claude`).
- ⏳ Phases 5–6 per the plan: registry admin polish, hardening. Streaming
  exists for chat on `/v1` (54); the CLI engines and the other doors answer whole.

See `AGENTS/STATE.md` for the live Now / Next snapshot.

## Data sources & dependencies

- OpenRouter `/models` + `/chat/completions` + `/images` + `/systemone` (decisions) (requires `OPENROUTER_API_KEY`).
- Reused connection patterns originate in sibling repos: `ort_bot` (OpenRouter,
  Deepgram, ElevenLabs, Codex-image, model cache, DB/config patterns),
  `telecodex_bot` (Codex CLI runner), `openai-auth-sync` (OAuth token sync).
- Codex OAuth shares `auth.json` with those repos — use a dedicated copy to avoid
  refresh-token rotation conflicts.
- Local models: UVDoc (Verhoeven, Magne, Sorkine-Hornung, SIGGRAPH Asia 2023;
  https://github.com/tanguymagne/UVDoc, **Apache-2.0**) via the grid-output ONNX
  export https://huggingface.co/fredcallagan/uvdoc-grid-onnx (Apache-2.0,
  `UVDoc_grid.onnx` + `.data`, sha256 pinned in `deploy/fetch-models.sh`).
  Runtime: `onnxruntime` (CPU build), `opencv-python-headless`, `numpy` — the
  `local` extra in `pyproject.toml`; no CUDA, no GUI toolkit.
