#!/usr/bin/env python3
"""Add the `/blobs/` location to a live nginx config of the router.

The template (`nginx-model-router.conf`) cannot be copied over a config certbot
has rewritten, so this puts in the three pieces that are missing: two zone
lines beside the existing ones and the location block before `location /`.

    sudo python3 deploy/nginx-add-blobs.py            # show the change
    sudo python3 deploy/nginx-add-blobs.py --apply    # make it and reload nginx

The previous file is kept in /var/backups. A config nginx does not accept is
put back, and nginx is not reloaded.
"""

from __future__ import annotations

import argparse
import difflib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ZONES = (
    "limit_req_zone $binary_remote_addr zone=mr_files:10m rate=50r/s;\n"
    "limit_conn_zone $binary_remote_addr zone=mr_file_conns:10m;\n"
)
BLOCK = """\
    # Stored files: counters of their own. Over HTTP/2 every request in flight
    # is a connection, and a page of previews alone is 40 of them.
    location /blobs/ {{
        limit_req zone=mr_files burst=200 nodelay;
        limit_conn mr_file_conns 200;
{error_page}        proxy_pass {upstream};
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }}

"""
LOOK_IN = ("sites-enabled/*", "conf.d/*.conf", "servers/*.conf")


class Unfit(Exception):
    """The config is not the shape this script knows how to edit."""


def edited(text: str) -> str:
    if "zone=mr_file" in text or re.search(r"^\s*location /blobs/", text, re.M):
        raise Unfit("the config already has a /blobs/ location or its zones")
    zone = re.search(r"^[ \t]*limit_conn_zone[^\n]*zone=mr_conns:[^\n]*\n", text, re.M)
    if zone is None:
        raise Unfit("no `limit_conn_zone ... zone=mr_conns` line to put the zones after")
    # The console's server is the one with /mcp; the host that serves signed
    # links has a `location /` too, and must not get this block.
    mcp = re.search(r"^[ \t]*location /mcp\b", text, re.M)
    root = mcp and re.compile(r"^[ \t]*location / \{[^}]*\}", re.M).search(text, mcp.end())
    if not root or re.search(r"^server\b", text[mcp.end():root.start()], re.M):
        raise Unfit("no `location / {` after `location /mcp` in the same server block")
    upstream = re.search(r"proxy_pass\s+([^;]+);", root.group())
    if upstream is None:
        raise Unfit("`location /` has no proxy_pass to copy")
    # Above the comment that belongs to `location /`, not between the two.
    at = root.start()
    while True:
        previous = text.rfind("\n", 0, at - 1) + 1
        if at == 0 or not text[previous:at].lstrip().startswith("#"):
            break
        at = previous
    error_page = (
        "        error_page 429 @too_many_requests;\n"
        if "location @too_many_requests" in text else ""
    )
    block = BLOCK.format(error_page=error_page, upstream=upstream.group(1))
    return text[: zone.end()] + ZONES + text[zone.end():at] + block + text[at:]


def find(root: Path) -> Path:
    found = {
        path.resolve()
        for pattern in LOOK_IN for path in root.glob(pattern)
        if path.is_file() and "zone=mr_conns" in path.read_text(errors="replace")
    }
    if len(found) != 1:
        names = ", ".join(map(str, sorted(found))) or "none"
        raise Unfit(f"expected one router config under {root}, found: {names}; name it with --file")
    return found.pop()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--file", type=Path, help="the config, when it is not found by itself")
    parser.add_argument("--apply", action="store_true", help="write it and reload nginx")
    args = parser.parse_args()
    try:
        path = args.file.resolve() if args.file else find(Path("/etc/nginx"))
        old = path.read_text()
        new = edited(old)
    except (Unfit, OSError) as exc:
        print(f"Nothing changed: {exc}", file=sys.stderr)
        return 1
    print("".join(difflib.unified_diff(
        old.splitlines(True), new.splitlines(True), str(path), str(path)
    )))
    if not args.apply:
        print("Nothing changed yet. Run again with --apply.")
        return 0
    backup = Path("/var/backups") / f"{path.name}.{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(path, backup)
    path.write_text(new)
    if subprocess.run(["nginx", "-t"]).returncode != 0:
        path.write_text(old)
        print("nginx refused the new config; the old one is back.", file=sys.stderr)
        return 1
    subprocess.run(["systemctl", "reload", "nginx"], check=True)
    print(f"Done, nginx is reloaded. The previous config: {backup}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
