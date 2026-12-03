"""Update from the console (SPEC 53).

Three layers. The runner is driven against real git repositories made in a
temporary directory, with the parts that touch other processes replaced: what
it does to a checkout is the thing that must not be guessed. The service is
what the web process keeps: the mode, the requests, the settling of a runner
that died. And the routes go through the shared app with the service swapped
for one that points at a temporary checkout.
"""

from __future__ import annotations

import fcntl
import json
import os
import signal
import sqlite3
import subprocess
from pathlib import Path

import pytest

from router_mcp.config import Settings
from router_mcp.domain.errors import BadRequest, Conflict
from router_mcp.runtime import get_core
from router_mcp.selfupdate import runner as r
from router_mcp.selfupdate.service import UpdateService, resolve_mode

GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True,
        env={**os.environ, **GIT_ENV},
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def commit(repo: Path, name: str, text: str, message: str) -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repos(tmp_path, monkeypatch):
    """`upstream` is where commits are made, `origin.git` is what the
    installation fetches from, `app` is the installation's checkout."""
    for key, value in GIT_ENV.items():
        monkeypatch.setenv(key, value)
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    git(upstream, "init", "-q", "-b", "main")
    commit(upstream, "router_mcp/__init__.py", "", "first")
    origin = tmp_path / "origin.git"
    git(tmp_path, "clone", "-q", "--bare", str(upstream), str(origin))
    git(upstream, "remote", "add", "origin", str(origin))
    app = tmp_path / "app"
    git(tmp_path, "clone", "-q", str(origin), str(app))
    return upstream, app


def push(upstream: Path) -> None:
    git(upstream, "push", "-q", "origin", "main")


class FakeHost(r.Runner):
    """A runner whose host is scripted: which process ids are alive, whether
    `/health` answers, and what the import check says."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.signals: list[tuple[int, int]] = []
        self.living: set[int] = set()
        self.health_answers = True
        self.import_error: r.UpdateError | None = None
        self.commands: list[list[str]] = []
        self.next_pid = 5000
        self.respawn = True
        self.stop_seconds = 2
        self.health_seconds = 3

    def sleep(self, seconds):
        pass

    def alive(self, pid):
        return pid in self.living

    def signal(self, pid, sig):
        self.signals.append((pid, sig))
        if pid in self.living:
            self.living.discard(pid)
            if self.respawn:
                # The supervisor starts the service again; the new process
                # writes its id where the runner reads it.
                self.next_pid += 1
                self.living.add(self.next_pid)
                (self.data_dir / r.PID_FILE).write_text(str(self.next_pid))

    def healthy(self):
        return self.health_answers(self) if callable(self.health_answers) else self.health_answers

    def import_check(self):
        if self.import_error:
            raise self.import_error

    def command(self, argv, *, timeout, code):
        self.commands.append(argv)


def host(app: Path, data: Path, **kwargs) -> FakeHost:
    data.mkdir(parents=True, exist_ok=True)
    fake = FakeHost(app_dir=app, data_dir=data, port=8088, **kwargs)
    fake.living.add(4000)
    (data / r.PID_FILE).write_text("4000")
    return fake


def request(data: Path, **fields) -> Path:
    path = data / r.REQUEST_FILE
    path.write_text(json.dumps({"id": fields.pop("id", "req-1"), **fields}))
    return path


# --- the runner: check -------------------------------------------------------


def test_a_check_lists_what_the_branch_has_ahead(repos, tmp_path):
    upstream, app = repos
    commit(upstream, "a.txt", "1", "second: a file")
    target = commit(upstream, "pyproject.toml", "[project]", "third: dependencies")
    push(upstream)

    fake = host(app, tmp_path / "data")
    found = fake.handle(request(tmp_path / "data", action="check", requested_by="admin"))

    assert found["status"] == "ok" and found["behind"] == 2 and found["ahead"] == 0
    assert found["remote"]["commit"] == target
    assert [c["subject"] for c in found["commits"]] == ["third: dependencies", "second: a file"]
    assert found["deps_changed"] is True and found["weights_changed"] is False
    assert found["blockers"] == []
    # Nothing moved: a check only fetches.
    assert git(app, "rev-parse", "HEAD") == found["head"]["commit"] != target
    state = r.read_json(tmp_path / "data" / r.STATE_FILE)
    assert state["check"]["request_id"] == "req-1" and state["check"]["requested_by"] == "admin"


def test_a_check_names_what_blocks_a_fast_forward(repos, tmp_path):
    upstream, app = repos
    commit(upstream, "a.txt", "1", "second")
    push(upstream)
    (app / "router_mcp/__init__.py").write_text("# edited in place\n")
    commit(app, "local.txt", "x", "a commit the remote does not have")
    (app / "router_mcp/__init__.py").write_text("# edited again\n")

    found = host(app, tmp_path / "data").check({"id": "c"})
    assert found["behind"] == 1 and found["ahead"] == 1
    assert set(found["blockers"]) == {"dirty", "diverged"}

    git(app, "checkout", "-q", "-b", "side")
    assert "other_branch" in host(app, tmp_path / "data").check({"id": "d"})["blockers"]


def test_a_check_that_cannot_fetch_says_so(repos, tmp_path):
    _, app = repos
    git(app, "remote", "set-url", "origin", str(tmp_path / "nowhere.git"))
    found = host(app, tmp_path / "data").check({"id": "c"})
    assert found["status"] == "failed" and found["error"]["code"] == "fetch_failed"


def test_one_request_is_answered_once(repos, tmp_path):
    _, app = repos
    fake = host(app, tmp_path / "data")
    path = request(tmp_path / "data", action="check")
    assert fake.handle(path)["status"] == "ok"
    # A path unit may fire twice for one write.
    assert fake.handle(path) is None
    assert fake.handle(request(tmp_path / "data", id="", action="check")) is None
    assert fake.handle(request(tmp_path / "data", id="x", action="format-disk")) is None


# --- the runner: update ------------------------------------------------------


def test_an_update_moves_the_checkout_and_restarts_the_service(repos, tmp_path):
    upstream, app = repos
    before = git(app, "rev-parse", "HEAD")
    target = commit(upstream, "a.txt", "1", "second")
    push(upstream)

    fake = host(app, tmp_path / "data")
    done = fake.handle(request(
        tmp_path / "data", action="apply", target=target, pid=4000, port=9999,
        requested_by="admin", backup="/data/router.db.before-update-abc",
    ))

    assert done["status"] == "ok" and done["from"] == before and done["to"] == target
    assert git(app, "rev-parse", "HEAD") == target
    assert fake.signals == [(4000, signal.SIGTERM)]
    assert fake.port == 9999
    assert [s["code"] for s in done["steps"]] == [
        "fetch", "merge", "import_check", "restart", "health", "done"]
    # No dependency changed, so nothing was installed.
    assert fake.commands == []
    assert done["backup"].endswith("before-update-abc") and done["finished_at"]
    # The check that led here is replaced by what is true now.
    check = r.read_json(tmp_path / "data" / r.STATE_FILE)["check"]
    assert check["behind"] == 0 and check["head"]["commit"] == target


def test_changed_dependencies_are_reinstalled_and_weights_fetched(repos, tmp_path, monkeypatch):
    upstream, app = repos
    commit(upstream, "pyproject.toml", "[project]", "dependencies")
    target = commit(upstream, "deploy/fetch-models.sh", "#!/bin/sh", "weights")
    push(upstream)
    monkeypatch.setattr(r, "find_installer", lambda python, extras: ["pip-of-the-venv", extras])

    fake = host(app, tmp_path / "data", extras="anthropic,local", models_dir="/models")
    done = fake.handle(request(tmp_path / "data", action="apply", target=target, pid=4000))

    assert done["status"] == "ok"
    assert fake.commands == [
        ["pip-of-the-venv", "anthropic,local"],
        ["bash", "deploy/fetch-models.sh", "/models"],
    ]
    assert [s["code"] for s in done["steps"]][:4] == ["fetch", "merge", "deps", "weights"]


def test_code_that_does_not_import_is_put_back_and_nothing_is_restarted(repos, tmp_path):
    upstream, app = repos
    before = git(app, "rev-parse", "HEAD")
    target = commit(upstream, "a.txt", "1", "second")
    push(upstream)

    fake = host(app, tmp_path / "data")
    fake.import_error = r.UpdateError("import_failed", "SyntaxError: invalid syntax")
    done = fake.handle(request(tmp_path / "data", action="apply", target=target, pid=4000))

    assert done["status"] == "failed"
    assert done["error"] == {"code": "import_failed", "detail": "SyntaxError: invalid syntax"}
    assert git(app, "rev-parse", "HEAD") == before
    assert fake.signals == [] and 4000 in fake.living


def test_a_service_that_does_not_answer_gets_its_old_code_back(repos, tmp_path):
    upstream, app = repos
    before = git(app, "rev-parse", "HEAD")
    target = commit(upstream, "a.txt", "1", "second")
    push(upstream)

    fake = host(app, tmp_path / "data")
    # Healthy only on the old code: the new one starts and never answers.
    fake.health_answers = lambda runner: git(app, "rev-parse", "HEAD") == before
    done = fake.handle(request(tmp_path / "data", action="apply", target=target, pid=4000))

    assert done["status"] == "rolled_back" and done["error"]["code"] == "no_health"
    assert git(app, "rev-parse", "HEAD") == before
    # The old process, then the new one that hung on the new code.
    assert [pid for pid, _ in fake.signals] == [4000, 5001]
    assert "put_back" in [s["code"] for s in done["steps"]]


def test_no_answer_on_the_old_code_either_is_a_failure(repos, tmp_path):
    upstream, app = repos
    target = commit(upstream, "a.txt", "1", "second")
    push(upstream)
    fake = host(app, tmp_path / "data")
    fake.health_answers = False
    done = fake.handle(request(tmp_path / "data", action="apply", target=target, pid=4000))
    assert done["status"] == "failed" and done["error"]["code"] == "no_health"


def test_an_old_process_that_still_answers_does_not_pass_for_the_new_one(repos, tmp_path):
    upstream, app = repos
    target = commit(upstream, "a.txt", "1", "second")
    push(upstream)
    fake = host(app, tmp_path / "data")
    fake.respawn = False       # no supervisor: nothing writes a new process id
    done = fake.handle(request(tmp_path / "data", action="apply", target=target, pid=4000))
    assert done["status"] != "ok"


def test_a_process_that_ignores_sigterm_is_killed(repos, tmp_path):
    upstream, app = repos
    target = commit(upstream, "a.txt", "1", "second")
    push(upstream)

    class Stubborn(FakeHost):
        def signal(self, pid, sig):
            if sig == signal.SIGTERM and pid == 4000:
                self.signals.append((pid, sig))
                return
            super().signal(pid, sig)

    data = tmp_path / "data"
    data.mkdir()
    fake = Stubborn(app_dir=app, data_dir=data, port=8088)
    fake.living.add(4000)
    (data / r.PID_FILE).write_text("4000")
    fake.stop_seconds = 0
    done = fake.handle(request(data, action="apply", target=target, pid=4000))
    assert fake.signals[:2] == [(4000, signal.SIGTERM), (4000, signal.SIGKILL)]
    assert done["status"] == "ok"


@pytest.mark.parametrize("change, code", [
    ("moved", "target_moved"), ("dirty", "dirty"), ("same", "nothing_to_do"),
])
def test_an_update_is_refused_when_the_ground_moved(repos, tmp_path, change, code):
    upstream, app = repos
    before = git(app, "rev-parse", "HEAD")
    target = commit(upstream, "a.txt", "1", "second")
    push(upstream)
    if change == "moved":
        commit(upstream, "b.txt", "2", "third, after the operator looked")
        push(upstream)
    elif change == "dirty":
        (app / "router_mcp/__init__.py").write_text("# edited in place\n")
    else:
        git(app, "pull", "-q", "--ff-only")
        before = target

    fake = host(app, tmp_path / "data")
    done = fake.handle(request(tmp_path / "data", action="apply", target=target, pid=4000))
    assert done["status"] == "failed" and done["error"]["code"] == code
    assert git(app, "rev-parse", "HEAD") == before and fake.signals == []


@pytest.mark.parametrize("fields", [
    {"target": "main", "pid": 4000},                     # a name, not a commit
    {"target": "--upload-pack=x" + "0" * 26, "pid": 4000},
    {"target": "0" * 40, "pid": 1},                      # init is nobody's service
    {"target": "0" * 40, "pid": "4000"},
    {"target": "0" * 40 + "\n", "pid": 4000},            # `$` would let this through
    {"target": "0" * 40, "pid": 4001},                   # not the process the service named
])
def test_a_request_that_is_not_a_commit_and_a_process_is_refused(repos, tmp_path, fields):
    _, app = repos
    fake = host(app, tmp_path / "data")
    done = fake.handle(request(tmp_path / "data", action="apply", **fields))
    assert done["status"] == "failed" and done["error"]["code"] == "bad_request"
    assert fake.signals == []


def test_settings_of_the_runner_are_not_a_way_in(tmp_path):
    for bad in ({"branch": "--force"}, {"branch": "a b"}, {"branch": "main\n"},
                {"extras": "x]; rm -rf ."}):
        with pytest.raises(r.UpdateError):
            r.Runner(app_dir=tmp_path, data_dir=tmp_path, **bad)
    # And they stop the start of the service, where somebody reads why.
    for bad in ({"SELF_UPDATE_BRANCH": "--force"}, {"SELF_UPDATE_EXTRAS": "a b"}):
        with pytest.raises(ValueError, match="SELF_UPDATE"):
            Settings(FX_SOURCE="off", **bad)


def test_anything_that_breaks_after_the_merge_puts_the_code_back(repos, tmp_path):
    upstream, app = repos
    before = git(app, "rev-parse", "HEAD")
    target = commit(upstream, "a.txt", "1", "second")
    push(upstream)

    fake = host(app, tmp_path / "data")

    def breaks():
        # Not an error this module names: a full disk, a signal, a bug.
        raise OSError(28, "No space left on device")

    fake.import_check = breaks
    done = fake.handle(request(tmp_path / "data", action="apply", target=target, pid=4000))

    assert done["status"] == "failed" and done["error"]["code"] == "runner_error"
    assert "No space left" in done["error"]["detail"]
    assert git(app, "rev-parse", "HEAD") == before and fake.signals == []
    assert done["steps"][-1]["code"] == "put_back"


def test_a_signal_to_the_runner_is_an_error_where_the_work_is(repos, tmp_path):
    upstream, app = repos
    before = git(app, "rev-parse", "HEAD")
    target = commit(upstream, "a.txt", "1", "second")
    push(upstream)
    fake = host(app, tmp_path / "data")

    def interrupted():
        raise r.UpdateError("interrupted", "signal 15")     # what `main` raises on SIGTERM

    fake.import_check = interrupted
    done = fake.handle(request(tmp_path / "data", action="apply", target=target, pid=4000))
    assert done["error"]["code"] == "interrupted" and git(app, "rev-parse", "HEAD") == before


def test_nothing_in_the_data_directory_is_followed_as_a_link(repos, tmp_path):
    _, app = repos
    data = tmp_path / "data"
    precious = tmp_path / "precious.txt"
    precious.write_text("the service may not write this")

    # The lock: opened, never truncated, never through a link.
    fake = host(app, data)
    (data / r.LOCK_FILE).symlink_to(precious)
    with pytest.raises(r.UpdateError, match="bad_data_dir"):
        fake.handle(request(data, action="check"))
    assert precious.read_text() == "the service may not write this"
    (data / r.LOCK_FILE).unlink()

    # The state and its temporary file: a link left there is replaced.
    (data / (r.STATE_FILE + ".tmp")).symlink_to(precious)
    (data / r.STATE_FILE).symlink_to(precious)
    assert fake.handle(request(data, action="check"))["status"] == "ok"
    assert precious.read_text() == "the service may not write this"
    assert not (data / r.STATE_FILE).is_symlink()

    # The directory itself.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(elsewhere)
    other = FakeHost(app_dir=app, data_dir=linked, port=8088)
    with pytest.raises(r.UpdateError, match="bad_data_dir"):
        other.handle(elsewhere / r.REQUEST_FILE)
    assert list(elsewhere.iterdir()) == []


def test_a_request_written_while_another_is_answered_is_answered_too(repos, tmp_path):
    _, app = repos
    data = tmp_path / "data"
    fake = host(app, data)
    answered: list[str] = []
    plain_check = fake.check

    def check_and_meanwhile(req):
        answered.append(req["id"])
        if req["id"] == "first":
            # The operator pressed again before the first answer was written.
            request(data, id="second", action="check")
        return plain_check(req)

    fake.check = check_and_meanwhile
    last = fake.handle(request(data, id="first", action="check"))
    assert answered == ["first", "second"] and last["request_id"] == "second"


def test_a_working_runner_is_known_by_its_lock(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    assert not r.runner_active(data)
    fd = r.open_lock(data)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert r.runner_active(data)
    finally:
        os.close(fd)
    assert not r.runner_active(data)


def test_the_installer_is_the_environments_own(monkeypatch):
    import sys

    argv = r.find_installer(sys.executable, "anthropic,local")
    # This environment has pip or uv; either way the package is reinstalled in
    # place with the extras, into this interpreter.
    assert argv[-2:] == ["-e", ".[anthropic,local]"]
    assert sys.executable in argv
    assert r.find_installer(sys.executable, "")[-1] == "."


# --- the service: mode, requests, settling -----------------------------------


def settings(tmp_path, **more) -> Settings:
    return Settings(DB_PATH=str(tmp_path / "data" / "router.db"), FX_SOURCE="off", **more)


def test_the_mode_follows_the_setting_and_the_host(repos, tmp_path):
    _, app = repos
    assert resolve_mode("off", app, {}) == ("off", "disabled")
    # A daemon of launchd is a child of process 1: something starts it again.
    assert resolve_mode("auto", app, {}, ppid=1) == ("direct", None)
    # Started from a shell: stopping it for an update would stop it for good.
    assert resolve_mode("auto", app, {}, ppid=4242) == ("off", "no_supervisor")
    # Unless the operator says a supervisor is there.
    assert resolve_mode("direct", app, {}, ppid=4242) == ("direct", None)
    # systemd ends the unit's processes with the unit: the runner cannot be a child.
    assert resolve_mode("auto", app, {"INVOCATION_ID": "abc"}, ppid=1) == ("off", "needs_unit")
    assert resolve_mode("request", app, {"INVOCATION_ID": "abc"}) == ("request", None)
    assert resolve_mode("auto", tmp_path, {}) == ("off", "not_a_checkout")
    assert resolve_mode("request", tmp_path, {}) == ("off", "not_a_checkout")
    with pytest.raises(ValueError, match="SELF_UPDATE"):
        Settings(SELF_UPDATE="yes", FX_SOURCE="off")


def service(tmp_path, app, mode="direct", spawn=None) -> UpdateService:
    """A service whose runner is run in this process, at once, by `spawn`."""
    made = UpdateService(
        settings(tmp_path, SELF_UPDATE=mode), app_dir=app,
        spawn=spawn or (lambda path: _run_here(made, path)),
    )
    return made


class _Done:
    def poll(self):
        return 0


def _run_here(made: UpdateService, path: Path):
    # The process to stop is this one, as the service wrote it; the stand-in
    # only pretends to stop it.
    made.dir.mkdir(parents=True, exist_ok=True)
    fake = FakeHost(app_dir=made.app_dir, data_dir=made.dir, port=8088)
    fake.living.add(os.getpid())
    (made.dir / r.PID_FILE).write_text(str(os.getpid()))
    fake.handle(path)
    return _Done()


async def test_the_service_asks_and_the_runner_answers(repos, tmp_path):
    upstream, app = repos
    made = service(tmp_path, app)
    made.startup()
    assert (made.dir / r.PID_FILE).read_text() == str(os.getpid())

    first = made.describe()
    assert first["mode"] == "direct" and first["check"] is None and not first["can_update"]
    assert first["running"]["subject"] == "first"

    target = commit(upstream, "a.txt", "1", "second")
    push(upstream)
    found = await made.check(user="admin")
    assert found["check"]["behind"] == 1 and found["can_update"] and not found["busy"]
    assert found["pending"] is None

    with pytest.raises(BadRequest):
        await made.start("main", user="admin", port=8088)
    with pytest.raises(Conflict, match="Check for updates first"):
        await made.start("0" * 40, user="admin", port=8088)


async def test_starting_an_update_copies_the_database_and_writes_the_request(repos, tmp_path):
    upstream, app = repos
    asked: list[dict] = []
    made = service(tmp_path, app)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    with sqlite3.connect(data / "router.db") as db:
        db.execute("create table t (x)")
        db.execute("insert into t values (7)")
    for old in ("aaa", "bbb", "ccc"):
        stale = data / f"router.db.before-update-{old}"
        stale.write_text("old")
        os.utime(stale, (1, 1))

    target = commit(upstream, "a.txt", "1", "second")
    push(upstream)
    found = await made.check(user="admin")
    short = found["check"]["head"]["short"]

    # From here the runner is not run: the request is only looked at.
    made._spawn = lambda path: asked.append(r.read_json(path)) or _Done()
    state = await made.start(target, user="admin", port=8123, active_runs=2)

    assert asked[0]["action"] == "apply" and asked[0]["target"] == target
    assert asked[0]["pid"] == os.getpid() and asked[0]["port"] == 8123
    assert asked[0]["requested_by"] == "admin"
    backup = Path(asked[0]["backup"])
    # Commit and time: a second try from the same commit keeps the first copy.
    assert backup.name.startswith(f"router.db.before-update-{short}-20")
    assert sqlite3.connect(backup).execute("select x from t").fetchone() == (7,)
    # The three newest copies are kept.
    assert len(list(data.glob("router.db.before-update-*"))) == 3
    assert state["busy"] and state["pending"]["action"] == "apply" and state["active_runs"] == 2
    with pytest.raises(Conflict, match="under way"):
        await made.start(target, user="admin", port=8123)
    with pytest.raises(Conflict, match="under way"):
        await made.check(user="admin")


async def test_a_check_still_being_answered_holds_the_next_one(repos, tmp_path):
    _, app = repos
    made = service(tmp_path, app, spawn=lambda path: _Done())     # nobody answers
    import router_mcp.selfupdate.service as module

    module_wait = module.CHECK_WAIT_SECONDS
    module.CHECK_WAIT_SECONDS = 0
    try:
        state = await made.check(user="admin")
        assert state["pending"]["action"] == "check" and not state["pending"]["stuck"]
        with pytest.raises(Conflict, match="still being answered"):
            await made.check(user="admin")
        with pytest.raises(Conflict):
            await made.start("0" * 40, user="admin", port=1)
    finally:
        module.CHECK_WAIT_SECONDS = module_wait


async def test_a_request_nobody_picks_up_is_reported(repos, tmp_path):
    _, app = repos
    made = service(tmp_path, app, mode="request")
    assert made.mode == "request"
    made.dir.mkdir(parents=True)
    (made.dir / r.REQUEST_FILE).write_text(json.dumps(
        {"id": "x", "action": "apply", "at": r.now_iso(), "ts": 1.0}))
    state = made.describe()
    # In `request` mode nothing is spawned; an unanswered request is the sign
    # that the host's unit is missing, and it must not hold the buttons forever.
    assert state["pending"]["stuck"] and not state["busy"]


def _left_running(made: UpdateService, to: str) -> None:
    made.dir.mkdir(parents=True, exist_ok=True)
    # The process id is this very process, alive: it is the lock that tells
    # whether a runner works, and nobody holds it.
    r.write_json(made.dir / r.STATE_FILE, {"update": {
        "status": "restarting", "to": to, "from": "0" * 40, "runner_pid": os.getpid(),
        "started_at": "2026-12-01T00:00:00+00:00", "steps": [],
    }})


def test_a_new_process_settles_an_update_whose_runner_is_gone(repos, tmp_path):
    _, app = repos
    head = git(app, "rev-parse", "HEAD")

    made = service(tmp_path, app)
    _left_running(made, head)
    made.startup()
    update = made.describe()["update"]
    assert update["status"] == "ok" and update["steps"][-1]["code"] == "settled"

    _left_running(made, "f" * 40)
    made.startup()
    update = made.describe()["update"]
    assert update["status"] == "failed" and update["error"]["code"] == "interrupted"

    # The runner died after the merge: the new code lies on disk and this
    # process, started before it, still runs the old. Not "ok", and not
    # "the old code was kept" either.
    made.running = {**made.running, "commit": "0" * 40}
    _left_running(made, head)
    made.startup()
    state = made.describe()
    assert state["update"]["status"] == "failed"
    assert state["update"]["error"]["code"] == "interrupted_on_new_code"
    assert state["restart_needed"] and not state["can_update"]


async def test_a_check_of_another_checkout_offers_nothing(repos, tmp_path):
    upstream, app = repos
    made = service(tmp_path, app)
    made.dir.mkdir(parents=True)
    other = {"commit": "e" * 40, "short": "eeeeeee", "subject": "elsewhere"}
    r.write_json(made.dir / r.STATE_FILE, {"check": {
        "status": "ok", "behind": 3, "blockers": [], "head": other,
        "remote": {"commit": "f" * 40}, "commits": [], "at": r.now_iso(),
    }})
    # It saw a checkout that is not the present one: history.
    state = made.describe()
    assert state["check"] is None and not state["can_update"] and not state["restart_needed"]


async def test_files_moved_under_a_running_service_ask_for_a_restart_first(repos, tmp_path):
    upstream, app = repos
    made = service(tmp_path, app)
    commit(upstream, "a.txt", "1", "second")
    push(upstream)
    # Somebody pulled by hand and did not restart.
    git(app, "pull", "-q", "--ff-only")
    target = commit(upstream, "b.txt", "2", "third")
    push(upstream)

    state = await made.check(user="admin")
    assert state["check"]["behind"] == 1 and state["disk"]["subject"] == "second"
    assert state["running"]["subject"] == "first"
    assert state["restart_needed"] and not state["can_update"]
    with pytest.raises(Conflict, match="restart the service first"):
        await made.start(target, user="admin", port=1)


def test_a_live_runner_is_left_to_finish(repos, tmp_path):
    _, app = repos
    made = service(tmp_path, app)
    made.dir.mkdir(parents=True)
    r.write_json(made.dir / r.STATE_FILE, {"update": {
        "status": "restarting", "to": "f" * 40, "runner_pid": 999999,
        "started_at": "2026-12-01T00:00:00+00:00", "steps": [],
    }})
    fd = r.open_lock(made.dir)
    fcntl.flock(fd, fcntl.LOCK_EX)       # a runner at work
    try:
        made.startup()
        assert made.describe()["update"]["status"] == "restarting"
        assert made.describe()["busy"]
    finally:
        os.close(fd)
    # Its process id being dead or alive changes nothing; the lock let go does.
    assert made.describe()["update"]["status"] == "failed"


def test_off_means_nothing_is_written(repos, tmp_path):
    _, app = repos
    made = service(tmp_path, app, mode="off")
    made.startup()
    assert not made.dir.exists()
    state = made.describe()
    assert state["mode"] == "off" and state["reason"] == "disabled" and not state["can_update"]
    assert state["running"]["subject"] == "first"


# --- the routes --------------------------------------------------------------


@pytest.fixture
def swapped(client, repos, tmp_path):
    """The shared app with its update service pointed at a temporary checkout
    and a runner that works in this process."""
    upstream, app = repos
    core = get_core()
    original = core.updates
    made = service(tmp_path, app)
    made.startup()
    core.updates = made
    yield upstream, app, made
    core.updates = original


def test_the_shared_app_has_updates_off(client):
    state = client.get("/api/v1/update").json()
    assert state["mode"] == "off" and state["reason"] == "disabled"
    assert client.post("/api/v1/update/check").status_code == 409
    assert client.post("/api/v1/update", json={"to": "0" * 40}).status_code == 409


def test_check_and_update_over_http(client, swapped):
    upstream, app, made = swapped
    target = commit(upstream, "a.txt", "1", "second")
    push(upstream)

    found = client.post("/api/v1/update/check").json()
    assert found["check"]["remote"]["commit"] == target and found["can_update"]
    assert found["check"]["commits"][0]["subject"] == "second"

    assert client.post("/api/v1/update", json={"to": "nope"}).status_code == 400
    assert client.post("/api/v1/update", json={"to": "0" * 40}).status_code == 409

    started = client.post("/api/v1/update", json={"to": target})
    assert started.status_code == 202, started.text
    # The stand-in runner finished before the answer was built.
    update = client.get("/api/v1/update").json()["update"]
    assert update["status"] == "ok" and update["to"] == target
    assert git(app, "rev-parse", "HEAD") == target


def test_a_project_token_sees_nothing_of_it(client, swapped):
    client.post("/api/v1/projects", json={"id": "su-app", "name": "su"})
    token = client.post("/api/v1/projects/su-app/tokens", json={"label": "t"}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    for method, path, body in (
        ("get", "/api/v1/update", None),
        ("post", "/api/v1/update/check", None),
        ("post", "/api/v1/update", {"to": "0" * 40}),
    ):
        answer = getattr(client, method)(path, headers=headers, **({"json": body} if body else {}))
        assert answer.status_code in (403, 404), (path, answer.status_code)
        assert "commit" not in answer.text
