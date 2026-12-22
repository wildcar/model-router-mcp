# Deployment runbook — model-router-mcp

Target host: this Linux server. The service runs under a dedicated system user
`modelrouter`, from `/opt/model-router-mcp`, behind nginx + TLS on a subdomain.
systemd keeps it alive (`Restart=always`); updates are applied manually with
`deploy/deploy.sh`.

| Thing | Value |
|-------|-------|
| App dir | `/opt/model-router-mcp` |
| Service user | `modelrouter` (system, nologin) |
| Service | `model-router-mcp.service` |
| Bind | `127.0.0.1:8088` (override `PORT`) |
| Env file | `/opt/model-router-mcp/.env` (chmod 600) |
| Data / logs | `/opt/model-router-mcp/{data,logs}` |
| Public URL | `https://router.example.com` (your subdomain) |

Run the steps as `keeper` (has passwordless sudo).

## 1. Create the service user

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin modelrouter
```

## 2. Deploy key (private repo + dedicated user)

So `modelrouter` can `git pull` on its own:

```bash
sudo -u modelrouter ssh-keygen -t ed25519 -N "" -f /home/modelrouter/.ssh/id_ed25519
sudo cat /home/modelrouter/.ssh/id_ed25519.pub
# Add it as a READ-ONLY deploy key (keeper is logged into gh):
gh repo deploy-key add /home/modelrouter/.ssh/id_ed25519.pub \
    -R wildcar/model-router-mcp -t modelrouter-host
# Trust GitHub's host key for the modelrouter user:
sudo -u modelrouter ssh-keyscan github.com | sudo -u modelrouter tee -a /home/modelrouter/.ssh/known_hosts
```

## 3. Clone

```bash
sudo mkdir -p /opt/model-router-mcp
sudo chown modelrouter:modelrouter /opt/model-router-mcp
sudo -u modelrouter git clone git@github.com:wildcar/model-router-mcp.git /opt/model-router-mcp
```

## 4. Configure secrets

```bash
cd /opt/model-router-mcp
sudo -u modelrouter cp .env.example .env
sudo -u modelrouter sed -i \
    -e 's|^HOST=.*|HOST=127.0.0.1|' \
    -e 's|^PORT=.*|PORT=8088|' \
    -e 's|^DB_PATH=.*|DB_PATH=/opt/model-router-mcp/data/router.db|' \
    -e 's|^BLOB_DIR=.*|BLOB_DIR=/opt/model-router-mcp/data/blobs|' \
    -e 's|^LOG_FILE=.*|LOG_FILE=/opt/model-router-mcp/logs/router.log|' \
    .env
# Fill the rest by editing .env (as root/keeper):
#   OPENROUTER_API_KEY=...
#   WEB_AUTH_HTPASSWD=/etc/nginx/model-router.htpasswd   # required: without it the console and /api are open
#   MCP_ALLOWED_HOSTS=router.example.com # else /mcp via nginx answers 421 Invalid Host header
sudo chmod 600 .env
```

### Public file links — required whenever Replicate is enabled

Not optional, and the failure is silent until it costs a user a request.
Replicate takes a file input as a URL, or inline as a data URI up to **256 KB**
(`DATA_URI_LIMIT`). A photo taken on a phone is 2–5 MB, so with these unset
*every* image request from a mobile client fails at the adapter:

```bash
#   PUBLIC_BLOB_BASE_URL=https://blob.example.org   # resolves to this service
#   PUBLIC_BLOB_SIGNING_KEY=$(openssl rand -hex 32)
```

Both, not one: without a key no link is ever issued (fail closed), so a base URL
on its own delivers nothing. The host needs its own nginx server block and
certificate pointed at the same upstream — see section 6.

The installation says so itself when they are missing: «Обзор» puts a line in the
work list, the provider reads «настроен наполовину» on «Подключения», and
`POST /api/v1/plan` for a task that carries a file returns it in `warnings`.
Check after the first start:

```bash
curl -fsS -u <web-user> https://router.example.com/api/v1/health/summary | jq .work
```

### Local model weights

The `local` provider computes models on this host (UVDoc first). `install.sh`
and `deploy.sh` both run `deploy/fetch-models.sh`, which downloads the weights
into `/opt/model-router-mcp/data/models/<model>/` and checks the sha256 pinned
in the script; present files cost one hash each. To run it by hand:

```bash
sudo -u modelrouter bash /opt/model-router-mcp/deploy/fetch-models.sh /opt/model-router-mcp/data/models
```

Without the files a run on such a model answers `model_not_loaded` (503) — an
installation error, not one to retry. The runtime libraries are the `local`
extra, which the scripts install (`.[anthropic,local]`); they are CPU builds and
pull no CUDA. Tunables in `.env`: `LOCAL_MODELS_DIR`, `LOCAL_MAX_CONCURRENCY`
(2: inference shares the CPU with the router), `LOCAL_RUN_TIMEOUT_SECONDS` (60).

## 5. Install the service

```bash
cd /opt/model-router-mcp
sudo APP_DIR=/opt/model-router-mcp SVC_USER=modelrouter PORT=8088 bash deploy/install.sh
curl -fsS http://127.0.0.1:8088/health        # -> {"status":"ok",...}
```

`install.sh` creates the venv, installs deps, templates `model-router-mcp.service`
into `/etc/systemd/system/`, and `enable --now`s it.

## 6. nginx + TLS

```bash
sudo cp deploy/nginx-model-router.conf /etc/nginx/sites-available/model-router
# edit server_name -> your subdomain
sudo ln -s /etc/nginx/sites-available/model-router /etc/nginx/sites-enabled/
sudo htpasswd -c /etc/nginx/model-router.htpasswd <web-user>   # web console users
sudo certbot --nginx -d router.example.com
sudo nginx -t && sudo systemctl reload nginx
```

Timeouts matter here: `/mcp` and `/api/cli` get 3600s, the rest of the console
600s. nginx defaults to 60s when `proxy_read_timeout` is unset, which answers 504
on a long `codex`/`claude` run while the subprocess keeps working.

Request limits (since 2026-12-02): the template counts requests and connections
per client address and answers 429 over the limit, before the application is
asked. `mr_calls` (20 a second, 60 at once) covers `/mcp` and `/api/`,
`mr_doors` (1 a second, 10 at once) the sign-in page and invitation links, and
one address holds at most 40 connections. Applications that share an address
share the numbers: raise the rate in the `limit_req_zone` lines if honest
traffic meets a 429 (`grep "limiting requests" /var/log/nginx/error.log` shows
who did). To add the limits to a config that is already live, copy five things
from the template by hand: the three `limit_*_zone` lines above the server
blocks; `limit_req_status`, `limit_conn_status` and `limit_conn` into the TLS
server block; the `limit_req` line into `/mcp` and the `cli|runs` location;
the `@too_many_requests` location with its `error_page 429` lines, which make
the refusal a JSON error for programs; and the four new locations (`= /login`,
`/invite/`, `/api/v1/invite/`, `/api/`).

Stored files (since 2026-12-22): `location /blobs/` with a counter of its own,
`mr_files` (50 a second, 200 at once), and `mr_file_conns` in place of the 40
connections: over HTTP/2 each request in flight is a connection, and a page of
«Картинки» with its 40 previews met that limit by itself. On a live config
`sudo python3 deploy/nginx-add-blobs.py` shows the change and `--apply` makes it,
keeps the old file in `/var/backups` and reloads nginx.

The OpenAI-compatible API (since 2026-12-21, ADR-0013): the template has a
`location /v1/` with the `mr_calls` limit, `proxy_buffering off` and the 3600s
timeouts of `/mcp`. A live config without it still serves `/v1` through
`location /`, and still streams, because the application sends
`X-Accel-Buffering: no` with every streamed answer; what it lacks is the
request limit, the JSON 429 and any answer longer than 600 seconds. Port the
block by hand, as below.

Do **not** copy this file over a config that is already live: certbot rewrites
`/etc/nginx/sites-available/model-router` in place, adding the TLS server block,
the real `server_name` and the 80 to 443 redirect. Copying the repo template over
it drops all three. On a host that already serves the site, port the changed
blocks by hand:

```bash
sudo cp -a /etc/nginx/sites-available/model-router \
           /etc/nginx/sites-available/model-router.bak.$(date +%F-%H%M)
sudo diff -u /etc/nginx/sites-available/model-router \
             /opt/model-router-mcp/deploy/nginx-model-router.conf
sudo nano /etc/nginx/sites-available/model-router     # apply the proxy_* changes
sudo nginx -t && sudo systemctl reload nginx
```

`nginx -t` and the reload cover every site on the host, so read the test output
before reloading. Rollback is `cp` of the `.bak` file plus another reload.

## Updating (routine)

```bash
bash /opt/model-router-mcp/deploy/deploy.sh
```

It pulls `origin/main` (as `modelrouter`), reinstalls deps, restarts the service,
and waits for `/health`. Override `APP_DIR`, `SVC_USER`, `BRANCH`, `PORT` via env.

### Updating from the console

«Обзор», card «Версия и обновление»: «Проверить обновления» lists the commits
the branch has ahead of the installation, «Обновить и перезапустить» moves to
them. Contract: `AGENTS/SPEC.md`, "Update from the console (53)".

The service cannot do this by itself here: its unit mounts the code read-only
and every process it starts ends with it. So the console writes
`data/update/request.json`, a path unit sees the write and starts the runner
as `modelrouter`. Once per host:

```bash
cd /opt/model-router-mcp
for u in model-router-mcp-update.path model-router-mcp-update.service; do
  sed -e 's|__APP_DIR__|/opt/model-router-mcp|g' -e 's|__SVC_USER__|modelrouter|g' \
      deploy/$u | sudo tee /etc/systemd/system/$u >/dev/null
done
sudo -u modelrouter mkdir -p data/update
sudo systemctl daemon-reload
sudo systemctl enable --now model-router-mcp-update.path
echo 'SELF_UPDATE=request' | sudo -u modelrouter tee -a .env >/dev/null
sudo systemctl restart model-router-mcp
```

Do this after the code that knows the setting is deployed: an unknown key in
`.env` stops the start. (`deploy/install.sh` installs the two units on a new
host; the line in `.env` is still typed by hand.) Without the line the card says why it is unavailable
and offers nothing; `SELF_UPDATE=off` hides the buttons.

What the runner does, and in what order, is in the SPEC. Two things to know
when it goes wrong:

- `journalctl -u model-router-mcp-update` is the runner's own output;
  `data/update/state.json` is what the card shows.
- The runner goes forward only by fast-forward. After a `deploy.sh` (which
  resets hard) the checkout is clean and the button works; a file edited in
  place on the host blocks it (`dirty`) until the edit is committed or dropped.

`PORT` in `.env` should equal the port in the unit: the runner asks `/health`
on the port the console request came in on, and falls back to `.env`.

## Operations

```bash
sudo systemctl status model-router-mcp
sudo systemctl restart model-router-mcp
journalctl -u model-router-mcp -f
curl -fsS http://127.0.0.1:8088/health
```

- **MCP endpoint:** `https://router.example.com/mcp` — clients must send
  `Authorization: Bearer <project token>`. Tokens are issued in the console
  under «Проекты», one project per calling application; the same token works
  on `/api/v1`. A service on this host calling `127.0.0.1:8088` needs one too.
- **Web console:** `https://router.example.com/` — sign-in page `/login`, users
  from the htpasswd file named by `WEB_AUTH_HTPASSWD` in `.env`
  (`htpasswd -B` lines need `pip install bcrypt`; `-m`/apr1 works as is).
  `htpasswd` still adds users and changes passwords; a changed password ends
  that user's sessions. nginx itself does no Basic auth any more.

### Moving an existing host from nginx Basic auth to the login page

Order matters, so the console is never open in between:

1. Deploy the code (`deploy.sh`). Without `WEB_AUTH_HTPASSWD` nothing changes.
2. Add `WEB_AUTH_HTPASSWD=/etc/nginx/model-router.htpasswd` to `.env`, run
   `deploy.sh` again. Both gates are now on: the Basic dialog, then the page.
3. Drop both `auth_basic` / `auth_basic_user_file` pairs from the live nginx
   site, `sudo nginx -t && sudo systemctl reload nginx`. Only the page is left.

The htpasswd file must be readable by `modelrouter` (it is `644` by default).
- Crash recovery is automatic (`Restart=always`, `RestartSec=5`); the service is
  `enable`d so it starts on boot.

## Notes / caveats

- `.env`, `data/`, `logs/` are gitignored; `deploy.sh`'s `git reset --hard` leaves
  them untouched.
- **CLI engines (Phase 4):** when `claude`/`codex` adapters land, `modelrouter`
  won't see `keeper`'s OAuth (`~/.codex`, `~/.claude`). Grant the service user a
  readable auth copy (`CODEX_AUTH_PATH`) or run those via `keeper`. The Codex
  refresh token is single-use — use a dedicated `auth.json` (see ADR-0002 notes).
- **The dollar rate.** With `FX_SOURCE=cbr` (the default) the service makes one
  outbound GET to `www.cbr.ru` right after start and every six hours. A host
  that cannot or must not reach it runs with `FX_SOURCE=off`, and the operator
  types the rate on «Подключения». Without a rate a dollar request has no rouble
  figure and does not count toward a project's limit.
- Port `8088` must be free (`ss -ltnp`); if you change it, update both the unit
  (re-run `install.sh` with `PORT=`) and `nginx-model-router.conf`.
