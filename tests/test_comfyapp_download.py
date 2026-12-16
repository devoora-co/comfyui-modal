"""Download/delete safety and remote execution status handling."""
from __future__ import annotations

import io
import json
import pathlib
import sys
from types import ModuleType, SimpleNamespace

import pytest

from tests.test_comfyapp_run_prompt import _load_comfyapp


class _Volume:
    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1

    def reload(self) -> None:
        return None


@pytest.fixture
def comfyapp(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    module = _load_comfyapp(monkeypatch)
    models = tmp_path / "models"
    models.mkdir()
    monkeypatch.setattr(module, "MODELS_PATH", str(models))
    monkeypatch.setattr(module, "vol", _Volume())
    module.models_dir = models
    return module


class _FakeResponse:
    def __init__(self, data: bytes, total: int | None = None) -> None:
        self._data = data
        self.headers = {"content-length": str(total if total is not None else len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def raise_for_status(self) -> None:
        return None

    def iter_bytes(self, chunk_size: int = 1024):
        for i in range(0, len(self._data), chunk_size):
            yield self._data[i:i + chunk_size]


def _fake_httpx(monkeypatch: pytest.MonkeyPatch, data: bytes, total: int | None = None) -> None:
    fake = ModuleType("httpx")

    def stream(*_args, **_kwargs):
        return _FakeResponse(data, total)

    fake.stream = stream
    monkeypatch.setitem(sys.modules, "httpx", fake)


def test_download_is_atomic_and_verifies_length(comfyapp, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_httpx(monkeypatch, b"abcde")
    result = comfyapp.download_model_to_volume("https://x/model.safetensors", "model.safetensors", "checkpoints")

    dest = comfyapp.models_dir / "checkpoints" / "model.safetensors"
    assert result["status"] == "ok"
    assert dest.read_bytes() == b"abcde"
    assert not (comfyapp.models_dir / "checkpoints" / "model.safetensors.part").exists()

    _fake_httpx(monkeypatch, b"abcde", total=99)
    with pytest.raises(RuntimeError, match="Incomplete download"):
        comfyapp.download_model_to_volume("https://x/bad.safetensors", "bad.safetensors", "checkpoints")
    assert not (comfyapp.models_dir / "checkpoints" / "bad.safetensors").exists()
    assert not (comfyapp.models_dir / "checkpoints" / "bad.safetensors.part").exists()


def test_download_rejects_path_escape(comfyapp) -> None:
    with pytest.raises(ValueError):
        comfyapp.download_model_to_volume("https://x/m", "../evil.safetensors", "checkpoints")
    with pytest.raises(ValueError):
        comfyapp.download_model_to_volume("https://x/m", "m.safetensors", "../outside")


def test_delete_model_from_volume_handles_nested_files(comfyapp) -> None:
    target = comfyapp.models_dir / "loras" / "sdxl" / "detail.safetensors"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"weights")

    result = comfyapp.delete_model_from_volume("loras", "sdxl/detail.safetensors")

    assert result["status"] == "ok"
    assert not target.exists()
    with pytest.raises(ValueError):
        comfyapp.delete_model_from_volume("loras", "../escape.safetensors")


def test_poll_until_done_raises_on_remote_execution_error(comfyapp, monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self) -> bytes:
            return json.dumps(self._payload).encode()

    def fake_urlopen(_url):
        return FakeResponse({
            "prompt-1": {
                "status": {
                    "status_str": "error",
                    "completed": False,
                    "messages": [["execution_error", {
                        "node_type": "Loader",
                        "exception_message": "boom",
                    }]],
                },
                "outputs": {},
            },
        })

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    with pytest.raises(RuntimeError, match="Loader: boom"):
        comfyapp._ComfyAPIMixin()._poll_until_done("prompt-1", "client")
