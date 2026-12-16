"""Which ComfyUI core the Modal image runs, and which versions are installable.

The settings UI reads the local ComfyUI version, the version pinned in
comfyapp.py (what Modal runs), and the published versions from GitHub tags.
Installing a version rewrites the COMFYUI_PINNED_* constants in comfyapp.py
and bumps COMFYAPP_VERSION so the existing deploy flow rebuilds the image.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

GITHUB_REPO = "https://api.github.com/repos/Comfy-Org/ComfyUI"
GITHUB_TAGS_URL = f"{GITHUB_REPO}/tags?per_page=100"
_MAX_TAG_PAGES = 20

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
_LOCAL_VERSION_RE = re.compile(r'__version__\s*=\s*"([^"]+)"')
_PINNED_VERSION_RE = re.compile(r'^COMFYUI_PINNED_VERSION\s*=\s*"([^"]*)"', re.MULTILINE)
_PINNED_COMMIT_RE = re.compile(r'^COMFYUI_PINNED_COMMIT\s*=\s*"([^"]*)"', re.MULTILINE)
_APP_VERSION_RE = re.compile(r'^COMFYAPP_VERSION\s*=\s*"(\d+)\.(\d+)\.(\d+)"', re.MULTILINE)


def normalize_version(raw: str) -> str:
    """Accept "v1.2.3" or "1.2.3"; reject anything that is not plain semver."""
    text = str(raw or "").strip()
    if text.startswith("v"):
        text = text[1:]
    if not _VERSION_RE.match(text):
        raise ValueError(f"Invalid version: {raw!r}")
    return text


def _version_key(version: str) -> tuple[int, int, int]:
    return tuple(int(part) for part in version.split("."))  # type: ignore[return-value]


def read_local_version(comfy_root) -> str | None:
    """Version of the ComfyUI running this plugin, from its comfyui_version.py."""
    try:
        text = Path(comfy_root, "comfyui_version.py").read_text(encoding="utf-8")
    except OSError:
        return None
    match = _LOCAL_VERSION_RE.search(text)
    return match.group(1) if match else None


def parse_pinned(text: str) -> dict:
    """Pinned ComfyUI version/commit and app version from comfyapp.py source."""
    app = _APP_VERSION_RE.search(text)
    version = _PINNED_VERSION_RE.search(text)
    commit = _PINNED_COMMIT_RE.search(text)
    return {
        "version": version.group(1) if version else None,
        "commit": commit.group(1) if commit else None,
        "app_version": ".".join(app.groups()) if app else None,
    }


def read_pinned(comfyapp_path) -> dict:
    try:
        return parse_pinned(Path(comfyapp_path).read_text(encoding="utf-8"))
    except OSError:
        return {"version": None, "commit": None, "app_version": None}


def fetch_json(url: str, timeout: float = 15):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "comfyui-modal", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def parse_tags(data) -> list[dict]:
    """GitHub tags API payload -> [{version, tag, commit}], newest first."""
    entries = []
    for item in data or []:
        tag = str(item.get("name", ""))
        match = _TAG_RE.match(tag)
        if not match:
            continue
        commit = item.get("commit") or {}
        entries.append(
            {
                "version": ".".join(match.groups()),
                "tag": tag,
                "commit": commit.get("sha", ""),
                "commit_type": commit.get("type", "commit"),
            }
        )
    entries.sort(key=lambda e: _version_key(e["version"]), reverse=True)
    return entries


def fetch_available_tags(fetch=fetch_json) -> list[dict]:
    """All published semver tags, following GitHub pagination."""
    entries: list[dict] = []
    seen: set[str] = set()
    for page in range(1, _MAX_TAG_PAGES + 1):
        data = fetch(f"{GITHUB_TAGS_URL}&page={page}")
        if not isinstance(data, list) or not data:
            break
        for entry in parse_tags(data):
            if entry["version"] not in seen:
                seen.add(entry["version"])
                entries.append(entry)
        if len(data) < 100:
            break
    entries.sort(key=lambda e: _version_key(e["version"]), reverse=True)
    return entries


def _follow_tag_objects(sha: str, obj_type: str, fetch) -> str:
    for _ in range(5):
        if obj_type != "tag":
            break
        data = fetch(f"{GITHUB_REPO}/git/tags/{sha}")
        obj = data.get("object") or {}
        sha, obj_type = obj.get("sha", ""), obj.get("type", "commit")
    if not _COMMIT_RE.match(sha or ""):
        raise ValueError("Could not resolve a commit")
    return sha


def resolve_commit(entry: dict, fetch=fetch_json) -> str:
    """Commit SHA for a tag entry, following annotated tags if needed.

    The GitHub /tags response has no commit type field, so resolve the tag ref
    directly when possible; that catches annotated tags instead of returning
    their tag-object SHA as if it were a commit.
    """
    tag = entry.get("tag")
    if tag:
        ref = fetch(f"{GITHUB_REPO}/git/ref/tags/{urllib.parse.quote(str(tag), safe='')}")
        obj = ref.get("object") or {}
        sha, obj_type = obj.get("sha", ""), obj.get("type", "commit")
        try:
            return _follow_tag_objects(sha, obj_type, fetch)
        except ValueError as e:
            raise ValueError(f"Could not resolve a commit for v{entry.get('version')}") from e

    sha = entry.get("commit", "")
    obj_type = entry.get("commit_type", "commit")
    try:
        return _follow_tag_objects(sha, obj_type, fetch)
    except ValueError as e:
        raise ValueError(f"Could not resolve a commit for v{entry.get('version')}") from e


def pick_recommended(local_version: str | None, available: list[str]) -> tuple[str | None, str]:
    """Best version to install: the local one if published, else the newest.

    Matching the local core means workflows use identical nodes on Modal.
    `available` must be newest-first version strings.
    """
    if not available:
        return None, ""
    if local_version and local_version in available:
        return local_version, f"matches your local ComfyUI v{local_version}"
    if local_version:
        return available[0], f"newest available (your local v{local_version} is not a published tag)"
    return available[0], "newest available on GitHub"


def set_pinned_version(comfyapp_path, version: str, commit: str) -> str:
    """Rewrite the pin constants in comfyapp.py and bump COMFYAPP_VERSION's patch.

    Returns the new COMFYAPP_VERSION. Validation happens before any write, so
    a bad input leaves the file untouched.
    """
    version = normalize_version(version)
    if not _COMMIT_RE.match(str(commit or "")):
        raise ValueError(f"Invalid commit: {commit!r}")
    path = Path(comfyapp_path)
    # Work on raw text so CRLF checkouts keep their line endings.
    text = path.read_bytes().decode("utf-8")

    text, n_version = _PINNED_VERSION_RE.subn(
        f'COMFYUI_PINNED_VERSION = "{version}"', text, count=1
    )
    text, n_commit = _PINNED_COMMIT_RE.subn(
        f'COMFYUI_PINNED_COMMIT = "{commit}"', text, count=1
    )

    def _bump(match: re.Match) -> str:
        return f'COMFYAPP_VERSION = "{match.group(1)}.{match.group(2)}.{int(match.group(3)) + 1}"'

    text, n_app = _APP_VERSION_RE.subn(_bump, text, count=1)
    if n_version != 1 or n_commit != 1 or n_app != 1:
        raise ValueError("comfyapp.py pin constants not found; refusing to edit")
    new_version = re.search(r'^COMFYAPP_VERSION\s*=\s*"([^"]+)"', text, re.MULTILINE).group(1)

    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(text.encode("utf-8"))
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return new_version
