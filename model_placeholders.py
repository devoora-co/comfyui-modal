"""Local zero-byte placeholders for models stored on the Modal volume.

ComfyUI only lists model files it can see on local disk, so a model that lives
only on the Modal volume never shows up in node dropdowns. For each such model
we create an empty ``modal-<basename>`` file in the matching local ``models/``
folder (preserving subfolders). Before a workflow is sent to Modal, the
``modal-`` prefix is stripped again so the remote ComfyUI loads the real file.

Safety rules:
- Only zero-byte ``modal-*`` files are ever treated as placeholders, so a real
  model file is never deleted or overwritten.
- Folder and file names coming from the remote listing must be relative plain
  paths without ``..``; anything else is ignored.

This module runs only inside the local ComfyUI process and is not shipped to
the Modal images.
"""
from __future__ import annotations

import copy
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final

PLACEHOLDER_PREFIX: Final[str] = "modal-"


@dataclass(frozen=True, slots=True)
class PlaceholderSyncResult:
    created: tuple[str, ...]
    removed: tuple[str, ...]

    @property
    def changed(self) -> bool:
        return bool(self.created or self.removed)


def placeholder_name(filename: str) -> str:
    path = PurePosixPath(filename.replace("\\", "/"))
    name = f"{PLACEHOLDER_PREFIX}{path.name}"
    return str(path.parent / name) if str(path.parent) != "." else name


def is_placeholder(path: Path) -> bool:
    try:
        return (
            path.name.startswith(PLACEHOLDER_PREFIX)
            and path.is_file()
            and path.stat().st_size == 0
        )
    except OSError:
        return False


def _relative_parts(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, str) or not value or "\0" in value or "\\" in value:
        return None
    text = value
    if text.startswith("/"):
        return None
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return tuple(parts)


def _placeholder_path(models_root: Path, folder: str, filename: str) -> tuple[Path, Path] | None:
    if not _is_plain_name(folder):
        return None
    file_parts = _relative_parts(filename)
    if not file_parts:
        return None
    local_dir = models_root / folder
    real_path = local_dir.joinpath(*file_parts)
    dest = real_path.parent / f"{PLACEHOLDER_PREFIX}{real_path.name}"
    return real_path, dest


def local_reference(models_root: Path, folder: str, filename: str) -> str | None:
    """Return how a remote model is visible locally.

    ``"file"``: a real (non-empty) local copy exists under the same name.
    ``"placeholder"``: a ``modal-`` placeholder exists.
    ``None``: ComfyUI cannot see the model locally.
    """
    paths = _placeholder_path(models_root, folder, filename)
    if paths is None:
        return None
    real_path, dest = paths
    if _is_real_file(real_path):
        return "file"
    if is_placeholder(dest):
        return "placeholder"
    return None


def create_placeholder(models_root: Path, folder: str, filename: str) -> Path | None:
    """Create ``models_root/folder/modal-<filename>`` if it is needed.

    Returns the placeholder path when one exists after the call, or ``None``
    when no placeholder is needed (a real local copy exists) or allowed
    (invalid name, or a non-empty file already uses the placeholder name).
    """
    paths = _placeholder_path(models_root, folder, filename)
    if paths is None:
        return None
    real_path, dest = paths
    if _is_real_file(real_path):
        return None
    if dest.exists():
        return dest if is_placeholder(dest) else None
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.touch()
    return dest


def remove_placeholder(models_root: Path, folder: str, filename: str) -> bool:
    """Remove the placeholder for a model. Never removes non-empty files."""
    paths = _placeholder_path(models_root, folder, filename)
    if paths is None:
        return False
    _, dest = paths
    if not is_placeholder(dest):
        return False
    dest.unlink()
    return True


def _iter_placeholders(local_dir: Path):
    for current, dirnames, filenames in os.walk(local_dir):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        current_path = Path(current)
        for filename in sorted(filenames):
            path = current_path / filename
            if is_placeholder(path):
                yield path


def sync_placeholders(
    models_root: Path,
    remote_models: Iterable[Mapping[str, object]],
    folders: Iterable[str] | None = None,
) -> PlaceholderSyncResult:
    """Make local placeholders match a listing of remote models.

    ``remote_models`` items need ``folder`` and either ``name`` or ``path``
    keys (relative to the folder). Missing placeholders are created. Stale ones
    (no longer on the remote, or now shadowed by a real local copy) are removed,
    but only inside ``folders``. Pass ``folders`` when the listing covers only
    some folders; ``None`` means the listing is complete and every local folder
    is checked.
    """
    expected: set[tuple[str, str]] = set()
    for item in remote_models:
        folder = item.get("folder")
        raw_name = item.get("name", item.get("path"))
        if isinstance(folder, str) and _is_plain_name(folder):
            parts = _relative_parts(raw_name)
            if parts:
                expected.add((folder, "/".join(parts)))

    created: list[str] = []
    for folder, rel_name in sorted(expected):
        paths = _placeholder_path(models_root, folder, rel_name)
        if paths is None:
            continue
        _, dest = paths
        if dest.exists():
            continue
        if create_placeholder(models_root, folder, rel_name) is not None:
            created.append(f"{folder}/{dest.relative_to(models_root / folder).as_posix()}")

    if folders is None:
        scope = [p.name for p in _subdirectories(models_root)]
    else:
        scope = [f for f in folders if _is_plain_name(f)]

    removed: list[str] = []
    for folder in sorted(set(scope)):
        local_dir = models_root / folder
        if not local_dir.is_dir():
            continue
        for path in sorted(_iter_placeholders(local_dir)):
            relative = path.relative_to(local_dir).as_posix()
            parent = PurePosixPath(relative).parent
            real_rel = str(parent / path.name[len(PLACEHOLDER_PREFIX):]) if str(parent) != "." else path.name[len(PLACEHOLDER_PREFIX):]
            real_path = local_dir / real_rel
            shadowed = _is_real_file(real_path)
            if (folder, real_rel) not in expected or shadowed:
                path.unlink()
                removed.append(f"{folder}/{relative}")
                # Prune empty subdirectories left behind.
                parent_dir = path.parent
                while parent_dir != local_dir:
                    try:
                        parent_dir.rmdir()
                    except OSError:
                        break
                    parent_dir = parent_dir.parent

    return PlaceholderSyncResult(created=tuple(created), removed=tuple(removed))


def collect_placeholder_names(models_root: Path) -> frozenset[str]:
    """Relative paths of all placeholder files inside model folders."""
    names: set[str] = set()
    for local_dir in _subdirectories(models_root):
        try:
            for path in _iter_placeholders(local_dir):
                names.add(path.relative_to(local_dir).as_posix())
        except OSError:
            continue
    return frozenset(names)


def _strip_placeholder_path(value: str) -> str:
    path = PurePosixPath(value)
    base = path.name
    if not base.startswith(PLACEHOLDER_PREFIX):
        return value
    stripped = base[len(PLACEHOLDER_PREFIX):]
    return str(path.parent / stripped) if str(path.parent) != "." else stripped


def strip_placeholder_prefixes(
    workflow: dict[str, object],
    placeholder_names: Iterable[str],
) -> dict[str, object]:
    """Return a copy of an API-format workflow with placeholder names replaced.

    Only input values that exactly match an existing placeholder path (relative
    to its model folder) are rewritten, so unrelated strings that happen to
    start with ``modal-`` (for example a SaveImage ``filename_prefix``) are
    left alone.
    """
    names = frozenset(str(n).replace("\\", "/") for n in placeholder_names)
    prepared = copy.deepcopy(workflow)
    if not names:
        return prepared
    for node in prepared.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for key, value in inputs.items():
            if isinstance(value, str) and value.replace("\\", "/") in names:
                inputs[key] = _strip_placeholder_path(value)
    return prepared


def _is_plain_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value not in (".", "..")
        and "/" not in value
        and "\\" not in value
        and "\0" not in value
    )


def _is_real_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _subdirectories(root: Path) -> list[Path]:
    try:
        return [p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")]
    except OSError:
        return []
