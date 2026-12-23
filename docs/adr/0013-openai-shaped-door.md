# ADR-0013: An OpenAI-shaped door, `/v1`

**Status:** Accepted. The owner asked for the door on 2026-12-21 and named the
goal; the design below is the agent's and has not been reviewed by the owner
yet. Chat and models are implemented and checked with the official OpenAI
client against a local Ollama, embeddings and pictures since 2026-12-23
(sections 10 and 11); the rest of OpenAI's API (audio) is not.
**Date:** 2026-12-21
**Deciders:** wildcar, with the agent
**Scope:** new `router_mcp/web/openai_api.py` (the routes) and
`router_mcp/domain/stream.py` (the channel a streamed answer leaves by);
`app.py` (the gate, the error shape per path); `web/views.py` (OpenAI's error
envelope); `domain/messages.py` (`RouterRequest.required_params`,
`RouterResponse.tool_calls`); `domain/errors.py` (`unsupported_parameter`,
`stream_interrupted`); `adapters/base.py` (`PASSTHROUGH_PARAMS`, a streamed
request in the retry loop); `adapters/openai_compat.py` (the whole chat schema,
function calls, streaming); `routing/router.py` (a named pair, required
parameters, what the journal keeps of a message); `deploy/nginx-model-router.conf`.

---

## Context

The owner's case: a service already works against BotHub, or against another
service of the same kind, through the standard OpenAI API. The router should
take that service over with as little change as possible and add what the
router is for: other providers and local models behind one address, switching
between them by changing a model name, a limit with notices, authorization per
project, and no accounts to keep at each provider.

What the router had on 2026-12-21:

- Everything on the managing side: a project, its token, the pairs granted to
  it, a monthly limit in roubles with letters at the thresholds (ADR-0011).
- Two ways in, `/mcp` and `/api/v1`, both in the router's own shapes:
  `POST /api/v1/chat` takes `{text | messages, model_id, provider, params}` and
  answers with the `Run` envelope. A client written for OpenAI gets a 404.
- OpenAI's schema in one direction only: `adapters/openai_compat.py` speaks it
  to providers.
- No streaming anywhere, and no function calls: `RouterResponse` carried text,
  and an answer of `tool_calls` with no text was raised as `empty_response`.
  The adapters sent `temperature`, `max_tokens`, `top_p` and dropped the rest.

So the service in question could not be pointed at the router by changing its
base URL and key, which is the only change its owner should have to make.

## Decision

### 1. A third door, in OpenAI's shape

`GET /v1/models`, `GET /v1/models/{name}`, `POST /v1/chat/completions`. The
base URL for a client is `https://<router>/v1`, the API key is the project
token. Any other path under `/v1` answers 404 in OpenAI's error shape.

The door takes a project token and nothing else, like `/mcp`: a program is
always a project. No console session, and no exemption on an installation
without a console login.

### 2. It translates and decides nothing

A request becomes a `RouterRequest` and goes through `ModelRouter.dispatch`.
The grant, the perimeter, the monthly limit, the fallback policy, the journal
row and the cost are the code the other two doors run (ADR-0011, section 3).
Nothing about access or money is written a second time.

| OpenAI | Router |
|---|---|
| `model` | `model_id`, plus `provider_hint` for the `provider/model` form |
| `messages` | `messages`, as sent, marked `openai_messages` (section 4); a picture part makes the task `image-to-text` |
| `user` | `external_user_id` (`anonymous` when absent); not forwarded upstream |
| every other body field | `params` |
| `fallback` (not OpenAI's) | the router's fallback policy, for a client that can add a field |
| header `X-Router-Client` | `client_id` |

The journal row has `channel = "api"` and `tool = "v1/chat/completions"`.

### 3. A model's name

`model` is the registry id. It is the name the service already uses when the
row was created from the same provider's catalog, which is the usual case.

An id that two of the project's connections serve is listed once per
connection as `provider/model`, and that form is accepted for any row.

The list and the request are read by one rule: a name from `GET /v1/models`
means the row it is listed for, connection included. OpenRouter's ids have a
slash of their own (`openai/gpt-4.1-mini`), and such an id can spell the same
string as another row's `provider/model`. Then the row with the plain id is
listed in full as well (`openrouter/openai/gpt-4.1-mini`), so no name stands
for two rows and no row is left without one. Past the list, a bare id is the
router's to resolve and `provider/model` is a pair the project holds.

For this `ModelRouter._pinned` now honours a provider named together with a
model id: the caller gets that pair when it may use it. Before, the provider
was ignored once an id was pinned, and which of two rows answered was decided
by the registry's order. A pair the caller may not use falls through to the
old rules. This applies to `/api/v1/chat` and the MCP tools as well, where a
caller that sent both had been getting the first row.

`GET /v1/models` lists the granted, live rows that can hold a conversation
(`text-to-text` or `image-to-text`). An image or speech model is not listed
while this door cannot run it.

### 4. The whole chat schema, where the provider speaks it

`ProviderAdapter.PASSTHROUGH_PARAMS` names what an adapter forwards as the
caller sent it. It is apart from `SUPPORTED_PARAMS` because everything there
becomes a field on the console's «Прогон» form, and `tools` is not something
an operator types.

`openai-compat` forwards `max_completion_tokens`, `stop`, `seed`,
`frequency_penalty`, `presence_penalty`, `logit_bias`, `logprobs`,
`top_logprobs`, `response_format`, `tools`, `tool_choice`,
`parallel_tool_calls`, `functions`, `function_call`, `reasoning_effort`.
`n` other than 1 is refused: an answer is one choice.

The other adapters keep their own sets. A parameter they do not send is named
in `x_router.ignored_params`, as before. Three are different, because without
them the answer is another thing: `tools`, `functions`, and a `response_format`
other than text. A request carrying one is `required_params`, and a model
whose adapter would drop it is refused before the call with
`unsupported_parameter` (400). A substitute on the fallback ladder that would
drop it leaves the ladder.

An OpenAI-shaped service is a row. OpenRouter, DeepSeek or any other can be
added in «Подключения» as an `openai-compat` connection and then has all of
this. The built-in `openrouter`, `deepseek` and `claude-api` adapters answer
through `/v1` with text only.

The conversation has the same problem as the parameters. An OpenAI client may
send `content` as a list of parts (several libraries do so for plain text), an
assistant turn that is a function call, a `tool` turn. Adapters written before
this door read `content` as a string and skip a turn that is anything else,
without a word. So a `/v1` request is marked `openai_messages`, and an adapter
declares `OPENAI_MESSAGES` when it forwards the list as written
(`openai-compat`, `openrouter`, `deepseek`). Any other adapter is handed the
conversation as plain `{role, content}` text. A history plain text cannot
carry (a picture, a function call, a tool's result) is refused for such a
model before the call, with `unsupported_parameter` and `param: "messages"`,
and a substitute that could not read it leaves the ladder.

### 5. Function calls are an answer

`RouterResponse.tool_calls` holds them in OpenAI's shape. An answer of calls
and no text is no longer `empty_response`. The journal stores the calls as
JSON in the answer's text, so the row does not read as empty. The assistant
message is also kept as the server wrote it (`raw_meta["openai_message"]`) and
`/v1` returns that object, so a refusal or a legacy `function_call` survives.

### 6. Streaming, beside the return value

`stream: true` answers with server-sent events in OpenAI's chunk shape.

The contract of an adapter does not change: `generate` returns one whole
`RouterResponse`, and cost, the journal and the fallback policy stay built on
that. The answer leaves early through a channel beside it,
`domain/stream.py`, a ContextVar like `domain/progress.py`. The entry point
installs a sink. An adapter that can stream asks its provider for a stream,
hands each chunk to the sink, folds the chunks into a whole answer and returns
it. An adapter that cannot never looks at the sink, and the entry point sends
its whole answer as two chunks. So `stream: true` works with every model and
is a real stream with `openai-compat`.

- **Usage.** The adapter always asks upstream for
  `stream_options.include_usage`, because the run has to be priced. The client
  gets the closing usage chunk only if it asked for it, written from the
  normalized count, with `x_router` beside it. A server that streams without
  usage is booked by an estimate: three characters a token over everything
  that was sent (tool definitions included) and a flat thousand a picture,
  on the high side because the figure feeds a limit. It is marked
  `estimated_by_router` in the raw usage, named on the timeline, and the
  row's `cost_source` is `estimated`. A run with no tokens would be booked at
  zero and slip past a project's limit.
- **A refusal before the first chunk** is an ordinary HTTP error with its
  status. The handler waits for the first event before it starts the response.
- **A failure after the first chunk** is sent as an `error` event, and the
  stream ends without `[DONE]`. In the adapter it is `stream_interrupted`,
  which no fallback policy retries: another model would begin its own answer
  in the middle of the first one's. Its row keeps `cost_unknown`, since the
  provider very likely billed what it wrote.
  A stream the provider closes with no `finish_reason` and no `[DONE]` is
  the same failure: the connection ended politely and the answer did not.
- **A client that goes away does not stop the run.** The provider bills what
  it has written whether or not anyone reads it, and a cancelled row has no
  usage and no cost. Cancelling on disconnect would let a client read its
  answer, hang up before the last line and leave nothing booked against the
  project's limit; an ordinary «stop generating» button would do the same by
  accident. So the run goes on unread to its end, is priced and logged like
  any other, and is cancelled only after `DRAIN_SECONDS` (300). The price is
  that a caller cannot save money by hanging up.
- **Chunks name who is writing them.** `model` in a chunk is the name the
  caller used, or the substitute's id once a fallback has stepped in.

### 7. Errors in OpenAI's shape

On `/v1` an error is `{"error": {message, type, param, code, …}}`. `type` is
OpenAI's class for the HTTP status (`authentication_error`,
`permission_error`, `invalid_request_error`, `insufficient_quota` for 402,
`rate_limit_error`, `api_error`), which is how its clients choose an
exception. `code` is the router's stable code, the thing to branch on. The
router's other fields stay beside them (`log_id`, `retriable`, `hint`,
`retry_after_s`), and the class name the other doors put in `type` moves to
`router_type`. A refusal by the gate is in the same shape.

Every error carries `x-should-retry`, a header OpenAI's clients read, set from
the router's `retriable`. Without it they retry every 409 and 5xx twice, and a
retired model or a refused prompt fails the same way three times, each a row.

### 8. What the answer carries past OpenAI's fields

`id` is `chatcmpl-mr<log_id>` and `x-request-id` is `mr-<log_id>`, so a line in
the client's own log leads to the journal row. `x_router` holds `log_id`,
`provider`, `model_id`, `cost_usd`, `cost_rub`, `cost_source`, `latency_ms`,
`fallback` and `ignored_params`. `model` echoes the name the caller used,
unless a fallback substituted another model, in which case it names that one.

### 9. What the journal keeps of a message

A picture sent inside `messages` is megabytes of base64, and binary payloads
do not go into SQLite. The request snapshot is copied under a rule about size
and never about field names: a file arrives as `image_url`, `video_url`,
`input_audio`, a key some server made up or the arguments of a tool call, and
a list of names is always one short. A `data:` address is named with its
length. Any other long string is cut, to a few characters when it has no
spaces. Lists are cut at a hundred items, and the copy of `messages` and of
`params` each has a budget (60 000 and 20 000 characters). `request_text` is
built from that copy. The picture itself is not kept: a `/v1` request cannot
be replayed from the journal with its picture.

### 10. Embeddings (2026-12-23)

`POST /v1/embeddings` runs a task of its own, `text-to-embeddings`, on
`openai-compat` connections. Three things differ from a chat.

**No substitute.** An index filled by one model and searched with another
answers without an error and finds the wrong things. A policy that allows a
substitute is refused, and the router never picks the model itself.

**The model is known by its name.** Ollama and BotHub list embedding models as
bare ids beside chat ones, so they were chat rows. The adapter now reads the
id, and the operator can set a row's tasks by hand, which a sync keeps. The
alternative, asking the operator to mark every one, leaves an unpinned chat
free to land on an unmarked row.

**The vectors are not kept.** The journal has their count and length and at
most 4000 characters of the input. OpenAI's client asks for `base64` unless
told otherwise; the router asks the provider for numbers and packs them itself,
because not every server knows the format.

Not done: OpenRouter's own embeddings endpoint (its models are not in the
catalog the router reads), reranking.

### 11. Pictures (2026-12-23)

`/v1/images/generations` and `/v1/images/edits` are a mapping onto two tasks
the router already had, so any adapter that draws answers there.

**`response_format` is the router's.** OpenAI's own image models reject the
field and older servers need it, so forwarding it breaks one or the other. The
picture is in the blob store anyway: it goes back inline by default, or as a
signed link that expires. The default differs from OpenAI's for its oldest
models, which answered with links.

**A provider's own link is passed on, not fetched.** Failing the request would
lose a picture that is already paid for, and downloading an address a remote
server wrote opens the router's network to it. A client that reads only
`b64_json` gets nothing from such a server; for one of those the operator sets
`{"response_format": "b64_json"}` in the row's `default_params`.

**`n` above one is a promise.** An adapter that draws one picture at a time
refuses it. Other parameters keep the rule of section 4: dropped and named.

Not done: `stream` with partial pictures, `/v1/images/variations`, a JSON body
for edits, translating `size` into the aspect ratio OpenRouter reads.

## Consequences

- A service on the OpenAI API moves by changing the base URL and the key,
  provided its models are rows the project was granted. Switching to another
  provider or a local model is a change of `model`.
- A parameter set that used to need `extra_params` on each row (`seed`,
  `response_format`) now passes on every `openai-compat` row. `extra_params`
  remains for a server's own knobs (`chat_template_kwargs`).
- `/api/v1/chat` and the MCP tool `chat` gained the same parameters and
  function calls on `openai-compat` rows, since they share the adapter. Their
  `Run` envelope has no field for the calls: the journal text holds them.
- A request that names a provider together with a model id now gets that pair
  (section 3). An application that relied on the old order would notice. The
  three known clients were not checked for it.
- A task mismatch (a picture sent to a row that declares text only) is now
  `bad_request` (400) instead of the base error (500). It always was the
  caller's mistake, and a 500 reads as an outage to an OpenAI client.
- nginx: the template has a `/v1/` location (request limit, no buffering, a
  long timeout). A live config without it still streams, because the
  application sends `X-Accel-Buffering: no`; it lacks the limit and gets the
  600 seconds of `location /`.
- Accepted risk: a server that rejects `stream_options` would fail every
  streamed request. Ollama and BotHub accept it (BotHub checked on the second
  installation, 2026-12-21); vLLM is not checked.

Not done, in the order they are likely to be asked for:

1. `/v1/audio/transcriptions`, `/v1/audio/speech`. The tasks exist; the routes are a mapping each.
2. Function calls and streaming on the built-in `openrouter`, `deepseek` and
   `claude-api` adapters.
3. A name of the project's own for a pair (an alias), so the operator can move
   an application to another model without touching the application.
4. CORS, for a client that calls from a browser.
5. The picture of a `/v1` request in the blob store, so the row can be replayed.

## Alternatives considered

- **A proxy that forwards the body to the provider untouched.** The most
  faithful, and a second path around the grant, the limit and the journal: it
  could only work for OpenAI-shaped providers and would need its own copy of
  every check. Rejected for the reason ADR-0011 has one place of enforcement.
- **A `stream()` method on every adapter.** Eight adapters would change to
  serve one, and dispatch would need a second code path that logs and prices
  an answer it does not hold yet. The channel beside the return value leaves
  both as they are.
- **Forwarding every unknown body field.** A typo or a field of another
  vendor would reach a provider that may reject the whole request. The list
  is OpenAI's documented chat schema; a server's own knob stays an explicit
  `extra_params` on the row.
- **Dropping `tools` with a warning where the adapter cannot send them**, as
  every other parameter is treated. The caller's code waits for a function
  call and gets prose: a wrong answer that was paid for. Refused instead.
- **OpenAI's own error codes** (`model_not_found`, `invalid_api_key`). The
  router's codes say more (`model_not_allowed`, `limit_exceeded`,
  `outside_perimeter`) and are the ones the other two doors document; OpenAI's
  clients choose the exception by status, not by code.
- **A console session on `/v1`**, as on `/api`. Nothing in the console calls
  it, and a door that only programs use has one rule.
