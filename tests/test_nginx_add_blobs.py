"""The one-off that adds `/blobs/` to a live nginx config (deploy/)."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"
spec = importlib.util.spec_from_file_location("nginx_add_blobs", DEPLOY / "nginx-add-blobs.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

TEMPLATE = (DEPLOY / "nginx-model-router.conf").read_text()


def _before() -> str:
    """The template as it was live: no zones for files and no block."""
    text = re.sub(r"^limit_\w+_zone.*zone=mr_file.*\n", "", TEMPLATE, flags=re.M)
    return re.sub(
        r"    # Stored files:.*?location /blobs/ \{.*?\n    \}\n\n", "", text, flags=re.S
    )


def test_the_pieces_land_where_the_template_has_them():
    old = _before()
    assert "mr_file_conns 200" not in old and "location /blobs/" not in old
    new = tool.edited(old)
    # Only additions, and both of them once.
    kept = iter(new.splitlines())
    assert all(line in kept for line in old.splitlines())
    assert new.count("location /blobs/") == 1 and new.count("limit_conn mr_file_conns 200;") == 1
    console, _, links = new.partition("server_name blob.example.org")
    assert "location /blobs/" in console and "location /blobs/" not in links
    # Not between `location /` and the comment above it.
    assert re.search(r"\}\n\n    # Web console[^\n]*\n(    #[^\n]*\n)*    location / \{", new)
    with pytest.raises(tool.Unfit):
        tool.edited(new)


@pytest.mark.parametrize("drop", ["zone=mr_conns:10m", "location /mcp", "location / {"])
def test_an_unknown_shape_is_left_alone(drop):
    text = "\n".join(line for line in _before().splitlines() if drop not in line)
    with pytest.raises(tool.Unfit):
        tool.edited(text)
