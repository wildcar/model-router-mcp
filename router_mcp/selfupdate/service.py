"""What the web process keeps of the update: the mode, the requests it writes
and the state it reads (SPEC, «Update from the console (53)»).

It never fetches, merges or restarts. Those are the runner's, a separate
process (`runner.py`); here a request file is written and, when the
installation lets the web process start programs that outlive it, the runner
is started against it.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from router_mcp.config import BASE_DIR, Settings
from router_mcp.domain.errors import BadRequest, Conflict
from router_mcp.selfupdate import runner as r

logger = logging.getLogger(__name__)

MODES = ("auto", "direct", "request", "off")
KEEP_BACKUPS = 3
CHECK_WAIT_SECONDS = 20
# A request nobody picked up for this long is reported as such: in `request`
# mode it means the host's unit is not installed or not running.
PICKUP_SECONDS = 30
BUSY = ("running", "restarting")


def resolve_mode(
    setting: str, app_dir: Path, env: dict[str, str] | None = None, ppid: int | None = None
) -> tuple[str, str | None]:
    """`(mode, reason)`: `direct`, `request` or `off`, and why it is off."""
    env = os.environ if env is None else env
    ppid = os.getppid() if ppid is None else ppid
    if setting == "off":
        return "off", "disabled"
    if shutil.which("git") is None:
        return "off", "git_missing"
    if not (app_dir / ".git").exists():
        return "off", "not_a_checkout"
    if setting == "request":
        return "request", None
    writable = os.access(app_dir, os.W_OK) and os.access(app_dir / ".git", os.W_OK)
    if setting == "direct":
        # The operator's word that something starts the service again.
        return ("direct", None) if writable else ("off", "read_only")
    # systemd ends every process of a unit with the unit, the runner included,
    # and its hardened form mounts the code read-only: there the host has to
    # start the runner.
    if env.get("INVOCATION_ID"):
        return "off", "needs_unit"
    if not writable:
        return "off", "read_only"
    # The update ends this process and counts on a supervisor to start the
    # next one. A daemon of launchd is a child of process 1; a service started
    # from a shell is not, and stopping it would stop it for good.
    if ppid != 1:
        return "off", "no_supervisor"
    return "direct", None


def write_pid_file(settings: Settings) -> None:
    """The first thing a starting service does: the runner reads this to know
    which process came after the one it stopped, including one that then
    fails to come up."""
    if settings.self_update == "off":
        return
    try:
        directory = r.update_dir(settings.db_path)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / r.PID_FILE).write_text(str(os.getpid()))
    except OSError as exc:
        logger.warning("Update: the process id could not be written: %s", exc)


def _quiet_git_env() -> dict[str, str]:
    """For the reads this process makes itself. The home directory may be
    hidden from it (`ProtectHome`), and git stops on a config it may not read."""
    env = dict(os.environ)
    env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
    return env


class UpdateService:
    def __init__(
        self,
        settings: Settings,
        *,
        app_dir: Path | None = None,
        spawn: Any = None,
    ) -> None:
        self.app_dir = Path(app_dir or BASE_DIR)
        self.branch = settings.self_update_branch
        self.db_path = settings.db_path
        self.dir = r.update_dir(settings.db_path)
        self.mode, self.reason = resolve_mode(settings.self_update, self.app_dir)
        self.started_at = r.now_iso()
        self._spawn = spawn or self._spawn_runner
        self._children: list[subprocess.Popen] = []
        # One request at a time from this process: two operators pressing the
        # button together must not both get past "nothing is under way".
        self._asking = asyncio.Lock()
        self.running: dict[str, Any] | None = None
        if self.reason not in ("git_missing", "not_a_checkout"):
            try:
                self.running = r.commit_info(self.app_dir, "HEAD", env=_quiet_git_env())
            except r.UpdateError as exc:
                logger.warning("Update: the running commit could not be read: %s", exc)

    # --- start of the process ----------------------------------------------

    def startup(self) -> None:
        """Called once the service is about to answer: leave the process id
        where the runner looks for it, and settle an update whose runner is
        gone."""
        if self.mode == "off":
            return
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            (self.dir / r.PID_FILE).write_text(str(os.getpid()))
        except OSError as exc:
            logger.warning("Update: %s is not writable: %s", self.dir, exc)
            self.mode, self.reason = "off", "data_read_only"
            return
        self._settle()

    def _on_disk(self) -> dict[str, Any] | None:
        try:
            return r.commit_info(self.app_dir, "HEAD", env=_quiet_git_env())
        except r.UpdateError:
            return None

    def _settle(self) -> None:
        """An update left unfinished by a runner that no longer works gets its
        outcome from the facts. Only then: a working runner is the one writer,
        and it is known by the lock it holds, not by a process id."""
        state = r.read_json(self.dir / r.STATE_FILE) or {}
        update = state.get("update") or {}
        if update.get("status") not in BUSY or r.runner_active(self.dir):
            return
        target = update.get("to")
        on_disk = (self._on_disk() or {}).get("commit")
        runs_target = bool(self.running) and self.running["commit"] == target
        if runs_target and on_disk == target:
            update["status"] = "ok"
            update["steps"] = list(update.get("steps") or []) + [
                {"code": "settled", "at": r.now_iso(), "detail": ""}
            ]
        else:
            update["status"] = "failed"
            # The new code may be lying on disk under a service that still
            # runs the old: that is a different thing to tell the operator.
            update["error"] = {
                "code": "interrupted_on_new_code" if on_disk == target else "interrupted",
                "detail": "",
            }
        update["finished_at"] = r.now_iso()
        state["update"] = update
        r.write_json(self.dir / r.STATE_FILE, state)
        logger.warning("Update: the runner was gone, outcome settled as %s", update["status"])

    # --- reading -----------------------------------------------------------

    def _reap(self) -> None:
        self._children = [child for child in self._children if child.poll() is None]

    def describe(self, *, active_runs: int = 0) -> dict[str, Any]:
        self._reap()
        state = (r.read_json(self.dir / r.STATE_FILE) or {}) if self.mode != "off" else {}
        check = state.get("check")
        update = state.get("update")
        if update and update.get("status") in BUSY and not r.runner_active(self.dir):
            # The runner died without a restart of this process.
            self._settle()
            update = (r.read_json(self.dir / r.STATE_FILE) or {}).get("update")

        pending = None
        request = r.read_json(self.dir / r.REQUEST_FILE) if self.mode != "off" else None
        if request and request.get("id"):
            key = "check" if request.get("action") == "check" else "update"
            if (state.get(key) or {}).get("request_id") != request["id"]:
                waited = max(0, int(time.time() - float(request.get("ts") or time.time())))
                pending = {
                    "id": request["id"], "action": request.get("action"),
                    "at": request.get("at"), "waiting_seconds": waited,
                    "stuck": waited >= PICKUP_SECONDS,
                }

        busy = bool(update and update.get("status") in BUSY) or bool(
            pending and pending["action"] == "apply" and not pending["stuck"]
        )
        # The checkout as it is now, against the commit this process started
        # on. They differ when the files moved under a running service (a
        # deploy by hand without a restart, a runner that died after the
        # merge): then a restart comes before anything else. And a check that
        # saw another checkout than the present one is history.
        disk = self._on_disk() if self.mode != "off" else None
        restart_needed = bool(
            disk and self.running and not busy and disk["commit"] != self.running["commit"]
        )
        head = ((check or {}).get("head") or {}).get("commit")
        if check and disk and head and head != disk["commit"] and not busy:
            check = None
        blockers = list((check or {}).get("blockers") or [])
        can_update = (
            self.mode != "off" and not busy and not restart_needed and bool(check)
            and check.get("status") == "ok" and check.get("behind", 0) > 0 and not blockers
        )
        return {
            "mode": self.mode,
            "reason": self.reason,
            "branch": self.branch,
            "running": self.running,
            "disk": disk,
            "started_at": self.started_at,
            "check": check,
            "update": update,
            "pending": pending,
            "busy": busy,
            "restart_needed": restart_needed,
            "can_update": can_update,
            "blockers": blockers,
            "active_runs": active_runs,
        }

    # --- asking ------------------------------------------------------------

    def _require_on(self) -> None:
        if self.mode == "off":
            raise Conflict(f"Updating from the console is off here ({self.reason})")

    def _write_request(self, request: dict[str, Any]) -> Path:
        path = self.dir / r.REQUEST_FILE
        self.dir.mkdir(parents=True, exist_ok=True)
        request = {"id": uuid.uuid4().hex, "at": r.now_iso(), "ts": time.time(), **request}
        # Written in place and closed, not renamed into place: the host's path
        # unit fires on the close of this very file.
        import json

        with open(path, "w", encoding="utf-8") as handle:
            json.dump(request, handle, ensure_ascii=False)
        if self.mode == "direct":
            self._children.append(self._spawn(path))
        return path

    def _spawn_runner(self, request_path: Path) -> subprocess.Popen:
        """The runner in a session of its own: it has to outlive this process,
        which it is about to stop."""
        log = open(self.dir / r.RUNNER_LOG, "ab")
        try:
            return subprocess.Popen(
                [sys.executable, "-m", "router_mcp.selfupdate", "--request", str(request_path)],
                cwd=str(self.app_dir), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                start_new_session=True, close_fds=True,
            )
        finally:
            log.close()

    def _refuse_if_occupied(self, now: dict[str, Any]) -> None:
        if now["busy"]:
            raise Conflict("An update is under way")
        if now["pending"] and not now["pending"]["stuck"]:
            raise Conflict("The previous request is still being answered")

    async def check(self, *, user: str | None, active_runs: int = 0) -> dict[str, Any]:
        self._require_on()
        async with self._asking:
            self._refuse_if_occupied(self.describe())
            path = self._write_request({"action": "check", "requested_by": user})
        request_id = (r.read_json(path) or {}).get("id")
        deadline = time.monotonic() + CHECK_WAIT_SECONDS
        while time.monotonic() < deadline:
            await asyncio.sleep(0.3)
            state = r.read_json(self.dir / r.STATE_FILE) or {}
            if (state.get("check") or {}).get("request_id") == request_id:
                break
        return self.describe(active_runs=active_runs)

    async def start(
        self, target: str, *, user: str | None, port: int | None, active_runs: int = 0
    ) -> dict[str, Any]:
        self._require_on()
        if not r.COMMIT_RE.fullmatch(target or ""):
            raise BadRequest("`to` must be a full commit id (40 hex characters)")
        async with self._asking:
            return await self._start(target, user=user, port=port, active_runs=active_runs)

    async def _start(
        self, target: str, *, user: str | None, port: int | None, active_runs: int
    ) -> dict[str, Any]:
        now = self.describe()
        self._refuse_if_occupied(now)
        if now["restart_needed"]:
            raise Conflict("The checkout is not the commit that runs: restart the service first")
        check = now["check"] or {}
        if check.get("status") != "ok" or (check.get("remote") or {}).get("commit") != target:
            raise Conflict("Check for updates first: this commit is not what the last check found")
        if not now["can_update"]:
            raise Conflict(
                "Nothing to update to" if not check.get("behind")
                else f"The checkout cannot be fast-forwarded ({', '.join(now['blockers'])})"
            )
        try:
            backup = await asyncio.to_thread(self._backup_database, check["head"]["short"])
        except (OSError, sqlite3.Error) as exc:
            raise Conflict(f"The database could not be copied before the update: {exc}") from exc
        logger.warning(
            "Update requested by %s: %s -> %s", user, check["head"]["short"], target[:12]
        )
        self._write_request({
            "action": "apply", "target": target, "pid": os.getpid(), "port": port,
            "requested_by": user, "backup": backup,
        })
        return self.describe(active_runs=active_runs)

    def _backup_database(self, short: str) -> str | None:
        source = Path(self.db_path).expanduser().resolve()
        if not source.exists():
            return None
        # The time is in the name: a second try from the same commit, after an
        # update that was put back, must not replace the copy made before the
        # first, which is the one the failed code never touched.
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        target = source.with_name(f"{source.name}.before-update-{short}-{stamp}")
        src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(str(target))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        os.chmod(target, 0o600)
        old = sorted(
            source.parent.glob(f"{source.name}.before-update-*"),
            key=lambda p: p.stat().st_mtime, reverse=True,
        )
        for stale in old[KEEP_BACKUPS:]:
            try:
                stale.unlink()
            except OSError:
                pass
        return str(target)

