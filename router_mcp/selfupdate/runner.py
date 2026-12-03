"""The update runner: the process that moves a checkout forward and restarts
the service (SPEC, «Update from the console (53)»).

It is a process of its own on purpose. The web process cannot do this work:
under the hardened systemd unit it may not write the code, and anything it
starts dies with it; and a process cannot watch its own restart. So the web
process writes a request file and this module is run against it, either
detached by the web process (`SELF_UPDATE=auto`) or by the host
(`SELF_UPDATE=request`, a systemd path unit).

Standard library only, and everything it needs is imported before the checkout
moves: the code on disk changes under this process while it runs.

The request is written by the web process and is not trusted: the branch, the
extras and the port come from the installation's own settings, and the target
commit must be what the fetch of that branch returns.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

REQUEST_FILE = "request.json"
STATE_FILE = "state.json"
PID_FILE = "router.pid"
LOCK_FILE = "lock"
RUNNER_LOG = "runner.log"

REMOTE = "origin"
# Used with `fullmatch`: `$` would let a trailing newline through.
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
BRANCH_RE = re.compile(r"[A-Za-z0-9._/][A-Za-z0-9._/-]{0,99}")
EXTRAS_RE = re.compile(r"[A-Za-z0-9_,-]*")

MAX_COMMITS = 50
TAIL = 2000                 # characters of a tool's output kept in the state
STOP_SECONDS = 45           # SIGTERM, then SIGKILL
HEALTH_SECONDS = 120        # how long the supervisor's new process may take

FINAL = ("ok", "failed", "rolled_back")


class UpdateError(Exception):
    """A step failed. `code` is what the console words; `detail` is the tool's
    own text, shown as it is."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_json(path: Path, data: dict[str, Any]) -> None:
    """Whole file or nothing: the web process reads this while it is written.

    The directory is one the web process writes, and under the hardened unit
    the runner may write where the web process may not. So nothing here goes
    through a link: the temporary file is made afresh (`O_EXCL` refuses a link
    left under its name), and the rename replaces a link, it does not follow it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


def open_lock(data_dir: Path) -> int:
    """The lock file, opened without truncating it and without following a
    link: a runner holds an exclusive lock on it for as long as it works."""
    return os.open(data_dir / LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)


def runner_active(data_dir: Path) -> bool:
    """Whether a runner is at work, by the lock it holds. A process id would
    not do: after a reboot the number belongs to somebody else."""
    try:
        fd = open_lock(data_dir)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def pid_alive(pid: int | None) -> bool:
    if not pid or pid < 2:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _tail(text: str) -> str:
    text = (text or "").strip()
    return text if len(text) <= TAIL else "…" + text[-TAIL:]


def run_git(
    app_dir: Path, *args: str, timeout: int = 120, env: dict[str, str] | None = None
) -> str:
    """One git command in the checkout; its stdout, stripped. Never asks a
    question: a fetch that wants a password fails instead of hanging."""
    git = shutil.which("git")
    if git is None:
        raise UpdateError("git_missing")
    full_env = dict(os.environ if env is None else env)
    full_env.update({"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
    try:
        done = subprocess.run(
            [git, "-C", str(app_dir), *args],
            capture_output=True, text=True, timeout=timeout, env=full_env,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as exc:
        raise UpdateError("git_timeout", f"git {args[0]}: {timeout} s") from exc
    if done.returncode != 0:
        raise UpdateError("git_failed", _tail(f"git {args[0]}: {done.stderr or done.stdout}"))
    return done.stdout.strip()


def commit_info(app_dir: Path, rev: str = "HEAD", env: dict[str, str] | None = None) -> dict[str, Any]:
    line = run_git(app_dir, "log", "-1", "--format=%H%x1f%h%x1f%s%x1f%cI", rev, env=env)
    commit, short, subject, at = (line.split("\x1f") + ["", "", "", ""])[:4]
    return {"commit": commit, "short": short, "subject": subject, "at": at}


def survey(app_dir: Path, branch: str, *, fetch: bool = True) -> dict[str, Any]:
    """Where the checkout stands against the head of its branch on the remote."""
    if not (app_dir / ".git").exists():
        raise UpdateError("not_a_checkout")
    if fetch:
        try:
            run_git(
                app_dir, "fetch", "--quiet", REMOTE,
                f"+refs/heads/{branch}:refs/remotes/{REMOTE}/{branch}",
            )
        except UpdateError as exc:
            if exc.code == "git_failed":
                raise UpdateError("fetch_failed", exc.detail) from exc
            raise
    remote_ref = f"refs/remotes/{REMOTE}/{branch}"
    head = commit_info(app_dir, "HEAD")
    remote = commit_info(app_dir, remote_ref)
    behind = int(run_git(app_dir, "rev-list", "--count", f"HEAD..{remote_ref}"))
    ahead = int(run_git(app_dir, "rev-list", "--count", f"{remote_ref}..HEAD"))
    current = run_git(app_dir, "rev-parse", "--abbrev-ref", "HEAD")
    dirty = bool(run_git(app_dir, "status", "--porcelain", "--untracked-files=no"))

    commits: list[dict[str, Any]] = []
    changed: set[str] = set()
    if behind:
        log = run_git(
            app_dir, "log", f"-n{MAX_COMMITS}", "--format=%H%x1f%h%x1f%s%x1f%cI",
            f"HEAD..{remote_ref}",
        )
        for line in log.splitlines():
            commit, short, subject, at = (line.split("\x1f") + ["", "", "", ""])[:4]
            commits.append({"commit": commit, "short": short, "subject": subject, "at": at})
        changed = set(
            run_git(app_dir, "diff", "--name-only", "HEAD", remote_ref).splitlines()
        )

    blockers = []
    if current != branch:
        blockers.append("other_branch")
    if dirty:
        blockers.append("dirty")
    if ahead:
        blockers.append("diverged")
    return {
        "branch": branch,
        "current_branch": current,
        "head": head,
        "remote": remote,
        "behind": behind,
        "ahead": ahead,
        "commits": commits,
        "deps_changed": "pyproject.toml" in changed,
        "weights_changed": "deploy/fetch-models.sh" in changed,
        "blockers": blockers,
    }


def find_installer(python: str, extras: str) -> list[str]:
    """The command that reinstalls the package into this environment. A venv
    made by `uv` has no pip, and one made by `python -m venv` needs no uv."""
    spec = f".[{extras}]" if extras else "."
    probe = subprocess.run(
        [python, "-m", "pip", "--version"], capture_output=True, text=True,
        stdin=subprocess.DEVNULL,
    )
    if probe.returncode == 0:
        return [python, "-m", "pip", "install", "--quiet", "-e", spec]
    home = Path.home()
    uv = shutil.which("uv") or next(
        (str(p) for p in (
            home / ".local/bin/uv", home / ".cargo/bin/uv",
            Path("/opt/homebrew/bin/uv"), Path("/usr/local/bin/uv"),
        ) if p.exists()),
        None,
    )
    if uv:
        return [uv, "pip", "install", "--quiet", "--python", python, "-e", spec]
    raise UpdateError("no_installer")


class Runner:
    """One request, start to finish. The methods that touch other processes
    and the network are separate so that tests can stand in for them."""

    def __init__(
        self,
        *,
        app_dir: Path,
        data_dir: Path,
        branch: str = "main",
        extras: str = "anthropic,local",
        port: int = 8088,
        models_dir: str | None = None,
        python: str | None = None,
    ) -> None:
        if not BRANCH_RE.fullmatch(branch):
            raise UpdateError("bad_settings", f"branch {branch!r}")
        if not EXTRAS_RE.fullmatch(extras):
            raise UpdateError("bad_settings", f"extras {extras!r}")
        self.app_dir = Path(app_dir)
        self.data_dir = Path(data_dir)
        self.branch = branch
        self.extras = extras
        self.port = int(port)
        self.models_dir = models_dir
        self.python = python or sys.executable
        self.state_path = self.data_dir / STATE_FILE
        self.stop_seconds = STOP_SECONDS
        self.health_seconds = HEALTH_SECONDS

    # --- what tests replace ------------------------------------------------

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def alive(self, pid: int | None) -> bool:
        return pid_alive(pid)

    def signal(self, pid: int, sig: int) -> None:
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass

    def healthy(self) -> bool:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f"http://127.0.0.1:{self.port}/health", timeout=3) as resp:
                return resp.status == 200 and b'"ok"' in resp.read(200)
        except (OSError, urllib.error.URLError, ValueError):
            return False

    def service_pid(self) -> int | None:
        """The process that wrote the pid file last: the service writes it at
        every start."""
        try:
            return int((self.data_dir / PID_FILE).read_text().strip())
        except (OSError, ValueError):
            return None

    def command(self, argv: list[str], *, timeout: int, code: str) -> None:
        try:
            done = subprocess.run(
                argv, cwd=str(self.app_dir), capture_output=True, text=True,
                timeout=timeout, stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            raise UpdateError(code, f"{timeout} s") from exc
        except OSError as exc:
            raise UpdateError(code, str(exc)) from exc
        if done.returncode != 0:
            raise UpdateError(code, _tail(done.stderr or done.stdout))

    def import_check(self) -> None:
        self.command(
            [self.python, "-c", "import router_mcp.main"], timeout=180, code="import_failed"
        )

    # --- state -------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        return read_json(self.state_path) or {}

    def _save(self, key: str, record: dict[str, Any]) -> None:
        state = self._load()
        state[key] = record
        write_json(self.state_path, state)

    # --- check -------------------------------------------------------------

    def check(self, request: dict[str, Any]) -> dict[str, Any]:
        record: dict[str, Any] = {
            "request_id": request.get("id"),
            "requested_by": request.get("requested_by"),
            "at": now_iso(),
        }
        try:
            record.update(survey(self.app_dir, self.branch))
            record["status"] = "ok"
        except UpdateError as exc:
            record.update(status="failed", error={"code": exc.code, "detail": exc.detail})
        self._save("check", record)
        return record

    # --- update ------------------------------------------------------------

    def apply(self, request: dict[str, Any]) -> dict[str, Any]:
        target = str(request.get("target") or "")
        old_pid = request.get("pid")
        record: dict[str, Any] = {
            "request_id": request.get("id"),
            "requested_by": request.get("requested_by"),
            "status": "running",
            "from": None,
            "to": target,
            "started_at": now_iso(),
            "finished_at": None,
            "runner_pid": os.getpid(),
            "backup": request.get("backup"),
            "steps": [],
            "warnings": [],
            "error": None,
        }

        def step(code: str, detail: str = "") -> None:
            record["steps"].append({"code": code, "at": now_iso(), "detail": detail})
            self._save("update", record)

        def finish(status: str, error: UpdateError | None = None) -> dict[str, Any]:
            record["status"] = status
            record["finished_at"] = now_iso()
            if error is not None:
                record["error"] = {"code": error.code, "detail": error.detail}
            self._save("update", record)
            return record

        before: str | None = None
        moved = False
        try:
            if not COMMIT_RE.fullmatch(target):
                raise UpdateError("bad_request", "target is not a commit id")
            if not isinstance(old_pid, int) or old_pid < 2:
                raise UpdateError("bad_request", "no process id of the service")
            if old_pid != self.service_pid():
                # Otherwise the wait below would take the untouched service
                # for the new one.
                raise UpdateError("bad_request", "the process id is not the service's")
            # The port the service really listens on (uvicorn takes it from its
            # command line, which `.env` may not repeat). Loopback only, so a
            # wrong number can do no more than fail the health wait.
            port = request.get("port")
            if isinstance(port, int) and 0 < port < 65536:
                self.port = port

            step("fetch")
            found = survey(self.app_dir, self.branch)
            before = found["head"]["commit"]
            record["from"] = before
            if found["remote"]["commit"] != target:
                raise UpdateError("target_moved", found["remote"]["short"])
            if found["blockers"]:
                raise UpdateError(found["blockers"][0])
            if not found["behind"]:
                raise UpdateError("nothing_to_do")

            installer = find_installer(self.python, self.extras) if found["deps_changed"] else None

            step("merge", f"{found['head']['short']} → {found['remote']['short']}")
            run_git(self.app_dir, "merge", "--ff-only", "--quiet", target)
            moved = True

            if installer:
                step("deps")
                self.command(installer, timeout=1200, code="deps_failed")
            if found["weights_changed"] and self.models_dir:
                step("weights")
                try:
                    self.command(
                        ["bash", "deploy/fetch-models.sh", self.models_dir],
                        timeout=1800, code="weights_failed",
                    )
                except UpdateError as exc:
                    record["warnings"].append({"code": exc.code, "detail": exc.detail})

            step("import_check")
            self.import_check()
        except Exception as exc:  # noqa: BLE001 - the checkout must not be left moved
            # Not only the failures this module names: a full disk, a signal
            # (see `main`), anything. Up to here the service still runs the old
            # code, so the old code goes back under it.
            error = exc if isinstance(exc, UpdateError) else UpdateError(
                "runner_error", f"{type(exc).__name__}: {exc}"
            )
            if moved and before:
                try:
                    run_git(self.app_dir, "reset", "--hard", "--quiet", before)
                    record["steps"].append({"code": "put_back", "at": now_iso(), "detail": ""})
                except UpdateError as again:
                    record["warnings"].append({"code": "put_back_failed", "detail": again.detail})
            return finish("failed", error)

        # From here the running process is touched.
        record["status"] = "restarting"
        step("restart")
        self._stop(old_pid)
        step("health")
        if self._wait_healthy(not_pid=old_pid):
            step("done")
            self._recheck(request)
            return finish("ok")

        failure = UpdateError("no_health", f"no answer on /health in {self.health_seconds} s")
        step("put_back")
        try:
            run_git(self.app_dir, "reset", "--hard", "--quiet", before)
        except UpdateError as again:
            record["warnings"].append({"code": "put_back_failed", "detail": again.detail})
            return finish("failed", failure)
        # The service writes its process id as the first thing it does, so a
        # process that started on the new code and hangs, or is merely slow,
        # is known here and is stopped: it must not go on over a checkout
        # that was put back under it.
        new_pid = self.service_pid()
        if new_pid and new_pid != old_pid and self.alive(new_pid):
            self._stop(new_pid)
        step("health")
        if self._wait_healthy(not_pid=new_pid or old_pid):
            self._recheck(request)
            return finish("rolled_back", failure)
        return finish("failed", failure)

    def _recheck(self, request: dict[str, Any]) -> None:
        """After an update the check that led to it describes a checkout that
        no longer exists; replace it with what is true now, without asking the
        remote again."""
        try:
            record = {
                "request_id": request.get("id"), "requested_by": request.get("requested_by"),
                "at": now_iso(), "status": "ok", **survey(self.app_dir, self.branch, fetch=False),
            }
        except UpdateError:
            return
        self._save("check", record)

    def _stop(self, pid: int) -> None:
        self.signal(pid, signal.SIGTERM)
        deadline = time.monotonic() + self.stop_seconds
        while self.alive(pid) and time.monotonic() < deadline:
            self.sleep(0.5)
        if self.alive(pid):
            self.signal(pid, signal.SIGKILL)
            self.sleep(1)

    def _wait_healthy(self, *, not_pid: int | None) -> bool:
        """A process answers `/health`, and it is not the one that was told to
        stop: an old process that is slow to leave must not pass for the new."""
        deadline = time.monotonic() + self.health_seconds
        while time.monotonic() < deadline:
            current = self.service_pid()
            fresh = not_pid is None or (current is not None and current != not_pid)
            if fresh and self.healthy():
                return True
            self.sleep(1)
        return False

    # --- one request -------------------------------------------------------

    def handle(self, request_path: Path) -> dict[str, Any] | None:
        """Do what the request file asks, once. Two runners never work at the
        same time, and a request already answered is not answered again (a
        path unit may fire twice for one write)."""
        if self.data_dir.is_symlink():
            raise UpdateError("bad_data_dir", f"{self.data_dir} is a link")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            fd = open_lock(self.data_dir)
        except OSError as exc:
            raise UpdateError("bad_data_dir", f"lock: {exc}") from exc
        result: dict[str, Any] | None = None
        with os.fdopen(fd, "r+") as lock:
            # Blocking: a second runner waits for the first and then looks at
            # the request file as it is by then.
            fcntl.flock(lock, fcntl.LOCK_EX)
            # And again after each answer: a request written while this one
            # was being answered started no runner of its own that could act
            # (the host's path unit does not watch while its service runs).
            for _ in range(10):
                request = read_json(request_path)
                if not request or not request.get("id"):
                    break
                action = request.get("action")
                if action not in ("check", "apply"):
                    break
                key = "check" if action == "check" else "update"
                if (self._load().get(key) or {}).get("request_id") == request["id"]:
                    break
                result = self.check(request) if action == "check" else self.apply(request)
        return result


def runner_from_settings(app_dir: Path | None = None) -> Runner:
    """Built from the installation's own `.env`, not from the request."""
    from router_mcp.config import BASE_DIR, load_settings

    settings = load_settings()
    return Runner(
        app_dir=app_dir or BASE_DIR,
        data_dir=update_dir(settings.db_path),
        branch=settings.self_update_branch,
        extras=settings.self_update_extras,
        port=settings.port,
        models_dir=getattr(settings, "local_models_dir", None),
    )


def update_dir(db_path: str) -> Path:
    """Next to the database: the one place every installation lets the service
    write, the hardened unit included."""
    return Path(db_path).expanduser().resolve().parent / "update"


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m router_mcp.selfupdate")
    parser.add_argument("--request", required=True, help="the request file to act on")
    args = parser.parse_args(argv)

    def stopped(signum: int, _frame: Any) -> None:
        # Raised where the work is, so that a checkout moved forward and not
        # yet restarted on is put back (see `apply`).
        raise UpdateError("interrupted", f"signal {signum}")

    for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(signum, stopped)
    try:
        runner = runner_from_settings()
        result = runner.handle(Path(args.request))
    except Exception as exc:  # noqa: BLE001 - say what it was and leave
        print(f"update runner: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if result is not None:
        # The answer is in the state file. An update that was refused or put
        # back is not a failure of this program, and the host's unit must not
        # be marked failed for it.
        print(f"update runner: {result.get('status')}", file=sys.stderr)
    return 0
