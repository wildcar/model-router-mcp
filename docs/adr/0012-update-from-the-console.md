# ADR-0012: The console asks for an update, a separate process makes it

**Status:** Accepted
**Date:** 2026-12-03
**Deciders:** wildcar, with the agent
**Scope:** `router_mcp/selfupdate/` (`runner.py`, `service.py`), `web/api.py`
(`/update`, `/update/check`), `web/templates/overview.html`,
`web/static/js/pages/overview.js`, `config.py` (`SELF_UPDATE*`), `app.py`,
`bootstrap.py`, `deploy/model-router-mcp-update.path`,
`deploy/model-router-mcp-update.service`, `deploy/install.sh`, `deploy/DEPLOY.md`

---

## Context

Both installations were updated by hand: `deploy/deploy.sh` with sudo on the
Linux host, three shell commands on the macOS one. The owner asked for an
update from the web console (2026-12-03) and left the place in it open.

What stands in the way of "the server pulls and restarts itself":

- On the Linux host the unit is hardened (`ProtectSystem=strict`, only `data/`
  and `logs/` writable, `ProtectHome`, `NoNewPrivileges`). The web process
  cannot write its own code, cannot read the deploy key, and systemd ends
  every process of the unit with the unit: nothing it starts would see the
  restart through.
- On the macOS host none of that holds: the process owns its checkout and a
  child in a session of its own outlives it.
- A process cannot watch its own restart, and the step that matters is the one
  after it: does the new code answer.
- The personal server is reachable from the internet. Whatever the console can
  trigger, a stolen console session can trigger.

## Decision

**The place.** A card on «Обзор», «Версия и обновление», under the work list.
«Обзор» is where the installation itself is looked at (the service tile,
storage, notifications); an update is one card with two buttons, not a tenth
screen.

**The web process only asks.** It writes `data/update/request.json` and reads
`data/update/state.json`. The work is done by the runner,
`python -m router_mcp.selfupdate --request <file>`: standard library only, one
at a time under a file lock, each request answered once.

**Who starts the runner** is the installation's setting, `SELF_UPDATE`:

- `auto` (default): the web process starts it detached, in a session of its
  own, when it may write the checkout, is not under systemd and is a child of
  process 1 (a daemon of launchd: something starts it again). Otherwise the
  card says why the feature is unavailable. `direct` is the same on the
  operator's word, for a supervisor `auto` cannot see.
- `request`: the host starts it. A systemd path unit watches the request file
  and runs the runner as the service user, outside the sandbox. No root at
  run time: the runner signals the service's process, which the user may do,
  and `Restart=always` brings it back.
- `off`.

**The request file is the untrusted side.** Under the hardened unit the web
process cannot write the code and the runner can, so the runner follows no
link in `data/update`, takes the process to stop only if it is the one the
service itself recorded at its start, and knows another runner by a file lock
rather than by a process id.

**The request carries almost nothing.** The remote is `origin`, the branch
and the extras come from `.env`, which the sandboxed web process cannot write.
The request names a commit, and the runner takes it only if a fresh fetch of
the branch returns exactly that commit. It moves only by fast-forward; a local
edit or a local commit blocks the update instead of being discarded.

**The sequence** and its failure paths are in the SPEC, «Update from the
console (53)»: fetch, fast-forward, reinstall when `pyproject.toml` changed,
import check, SIGTERM, wait for `/health` from a process that is not the old
one, and the old commit back if no answer comes in two minutes. The web
process copies the database before it writes the request.

**No background check.** The service asks the remote only when the operator
presses the button.

## Consequences

- An operator updates without a shell, sees what is coming before agreeing,
  and sees afterwards what happened, step by step.
- A stolen console session can move the installation to the head of its own
  branch and restart it, and nothing else: not to another repository, not to
  another branch, not backwards. Whoever can push to that branch could do the
  same through `deploy.sh` a day later.
- The Linux host needs two more unit files and one line in `.env`, typed once
  with sudo. Until then the card explains itself and offers nothing.
- A crash at start costs up to two minutes of downtime before the old code is
  back: the runner cannot tell a slow start from a crash loop. Migrations and
  dependencies are not rolled back; the copy of the database is named in the
  state, restoring it is a human decision (rows written since would be lost).
- The unit files were written, not run: there is no Linux host with systemd in
  reach of this work. The direct mode was run for real on a throwaway instance
  under a stand-in supervisor (success, a commit that does not import, a
  commit that dies at start and is put back), not yet under launchd.
- `deploy.sh` stays: it is the way in when the service does not start at all.
- An independent review before the commit found, and this commit fixes: links
  in `data/update` followed by the runner (a sandboxed web process could make
  it overwrite a file of its choosing); an error or a signal after the merge
  leaving new code on disk while the state said the old was kept; `auto`
  stopping for good a service nobody restarts; a rollback that could not stop
  a new process that had not come up; a request lost when it arrived while a
  runner worked; "busy" for ever after a reboot (a process id reused); the
  console announcing an earlier update's success; the database copy replaced
  on a second try.

## Alternatives considered

- **The web process pulls and exits.** Impossible under the hardened unit, and
  nobody would be left to notice that the new code does not answer.
- **A root helper (`sudo systemctl restart` through sudoers, or a root update
  unit).** More privilege than the task needs: the service user already owns
  the checkout and may signal its own process.
- **Loosen the unit (`ReadWritePaths` over the code).** It would let a
  compromised web process rewrite the code it runs. The sandbox is the reason
  the request file can be untrusted.
- **One mode everywhere (a host-side watcher on macOS too).** A second
  LaunchDaemon needs sudo and lives in the host's own records; the direct mode
  works there today. The runner is the same program in both.
- **A page of its own.** One card does not need navigation, and «Обзор»
  already answers "what state is this installation in".
- **A periodic check with a badge.** An outbound call nobody asked for, on a
  host that may not reach the remote; the button is one click.
