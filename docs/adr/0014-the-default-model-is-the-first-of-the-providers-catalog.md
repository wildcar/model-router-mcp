# ADR-0014: The default model is the first of the provider's own catalog

**Status:** Accepted
**Date:** 2026-12-22
**Deciders:** wildcar, with the agent
**Scope:** `registry/models.py`, `storage/database.py` (`catalog_rank`),
`routing/router.py` (`_candidate_sort_key`), `adapters/codex_oauth.py`,
`bootstrap.py`, `config.py`, `.env.example`. Amends ADR-0010 ("Defaults follow").

---

## Context

ADR-0010 made a dead leader survivable and kept a slug in the code as the
default. On 2026-12-22 that slug, `gpt-5.6-sol`, was hidden from a fresh
account's catalog, the third in four months. `CODEX_CLIENT_VERSION=0.146.0` had
gone stale the same way: the list hides models that ask for a newer client, and
with that number it showed one model of nine.

Asked live the same day: the catalog marks no model as the default;
`/responses` refuses a request without a model, and `default` and `auto` too
(HTTP 400). It does publish `priority`, an order of its models, 1 first.

A request naming the provider and no model was already served, but with every
price unknown the tie was broken by id: the oldest model answered.

## Decision

- A catalog that publishes an order has it stored as `catalog_rank`, rewritten
  by every sync. Only codex-oauth does today.
- A request with a provider and no model goes to the best rank among rows equal
  by tier and price. Without a named provider the rank takes no part: it means
  nothing across providers, and must not pull requests to a subscription.
- The text model that leads a picture is the first active row in that order.
  `CODEX_IMAGE_MAIN_MODEL` is empty by default and still puts a slug first.
- `CODEX_COMMAND` defaults to `codex exec`: the CLI knows its own default.
- `CODEX_CLIENT_VERSION` defaults to `999.0.0`, above any release.

## Consequences

- A new or retired model is picked up by the next sync, with no edit and no
  restart. The default changes when the provider's order does; a caller that
  needs one model names it.
- The first of the list is the most capable model, and it uses the
  subscription's allowance accordingly.
- Before the first successful sync a new installation has no text rows of
  codex-oauth; a picture then fails with `hint.kind = refresh_catalog`.
- An `.env` with the old values keeps them.
- `CODEX_IMAGE_TOOL_MODEL=gpt-image-2` stays: it names the registry row, the
  backend does not read it.

## Alternatives considered

- **Newest slug by name.** The names follow no order one can rely on.
- **Cheapest or fastest.** The subscription publishes no prices.
