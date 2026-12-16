"""Version pinning: the settings UI installs a published ComfyUI tag on Modal."""
from __future__ import annotations

import pathlib

import pytest

from comfyui_versions import (
    normalize_version,
    parse_pinned,
    parse_tags,
    pick_recommended,
    read_local_version,
    resolve_commit,
    set_pinned_version,
)

COMMIT_A = "a" * 40
COMMIT_B = "b" * 40
COMMIT_C = "c" * 40


def test_parse_tags_filters_and_sorts_newest_first() -> None:
    data = [
        {"name": "v1.2.3", "commit": {"sha": COMMIT_A, "type": "commit"}},
        {"name": "v1.10.0", "commit": {"sha": COMMIT_B, "type": "commit"}},
        {"name": "v1.2.4rc1", "commit": {"sha": COMMIT_C, "type": "commit"}},
        {"name": "nightly", "commit": {"sha": COMMIT_C, "type": "commit"}},
        {"name": "1.9.9", "commit": {"sha": COMMIT_C, "type": "commit"}},
    ]

    tags = parse_tags(data)

    assert [t["version"] for t in tags] == ["1.10.0", "1.2.3"]
    assert tags[0]["commit"] == COMMIT_B


def test_pick_recommended_matches_local_then_latest() -> None:
    available = ["0.48.2", "0.48.1", "0.48.0"]

    version, reason = pick_recommended("0.48.1", available)
    assert version == "0.48.1"
    assert "matches your local" in reason

    version, reason = pick_recommended("9.9.9", available)
    assert version == "0.48.2"
    assert "newest available" in reason

    version, _ = pick_recommended(None, available)
    assert version == "0.48.2"

    assert pick_recommended("0.48.2", []) == (None, "")


def test_resolve_commit_follows_annotated_tags() -> None:
    entry = {"version": "1.2.3", "commit": COMMIT_A, "commit_type": "tag"}
    seen = []

    def fake_fetch(url):
        seen.append(url)
        return {"object": {"sha": COMMIT_B, "type": "commit"}}

    assert resolve_commit(entry, fetch=fake_fetch) == COMMIT_B
    assert seen == [
        "https://api.github.com/repos/Comfy-Org/ComfyUI/git/tags/" + COMMIT_A
    ]

    lightweight = {"version": "1.2.3", "commit": COMMIT_C, "commit_type": "commit"}
    assert resolve_commit(lightweight, fetch=fake_fetch) == COMMIT_C


def test_read_local_version(tmp_path: pathlib.Path) -> None:
    (tmp_path / "comfyui_version.py").write_text('__version__ = "0.48.2"\n')
    assert read_local_version(tmp_path) == "0.48.2"
    assert read_local_version(tmp_path / "missing") is None


def _comfyapp_text() -> str:
    return (
        'COMFYAPP_VERSION = "2.1.1"\n'
        'COMFYUI_PINNED_VERSION = "0.48.2"\n'
        f'COMFYUI_PINNED_COMMIT = "{COMMIT_A}"\n'
    )


def test_set_pinned_version_rewrites_and_bumps(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "comfyapp.py"
    path.write_text(_comfyapp_text())

    new_app_version = set_pinned_version(path, "v0.48.1", COMMIT_B)

    assert new_app_version == "2.1.2"
    pinned = parse_pinned(path.read_text())
    assert pinned["version"] == "0.48.1"
    assert pinned["commit"] == COMMIT_B
    assert pinned["app_version"] == "2.1.2"


def test_set_pinned_version_rejects_invalid_without_writing(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "comfyapp.py"
    path.write_text(_comfyapp_text())

    with pytest.raises(ValueError):
        set_pinned_version(path, "0.48", COMMIT_B)
    with pytest.raises(ValueError):
        set_pinned_version(path, "0.48.1", "not-a-commit")
    with pytest.raises(ValueError):
        normalize_version("latest; rm -rf /")

    assert path.read_text() == _comfyapp_text()
