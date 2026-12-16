"""GPU/config/price/version routes and deploy state."""
from __future__ import annotations

import asyncio
import pathlib
from types import SimpleNamespace

import pytest

from tests.test_placeholder_routes import _Request, _fake_client
from tests.test_preflight_routes import _load_node

COMMIT_A = "a" * 40
COMMIT_B = "b" * 40


def _client(state: dict, **overrides):
    def get_gpu(): return state["gpu"]
    def set_gpu(gpu): state["gpu"] = gpu
    def get_scaledown_window(): return state["window"]
    def set_scaledown_window(seconds):
        window = int(seconds)
        if not 2 <= window <= 3600:
            raise ValueError("scaledown_window must be between 2 and 3600 seconds")
        state["window"] = window
        return window
    return _fake_client(
        get_gpu=get_gpu, set_gpu=set_gpu,
        get_scaledown_window=get_scaledown_window,
        set_scaledown_window=set_scaledown_window,
        **overrides,
    )


def test_config_route_validates_before_applying(monkeypatch, tmp_path) -> None:
    state = {"gpu": "A10", "window": 10}
    _module, handlers = _load_node(monkeypatch, tmp_path, _client(state))

    resp = asyncio.run(handlers[("GET", "/comfymodal/config")](_Request()))
    assert resp.data == {"gpu": "A10", "scaledown_window": 10}

    resp = asyncio.run(handlers[("POST", "/comfymodal/config")](
        _Request({"gpu": "h100", "scaledown_window": 15}),
    ))
    assert resp.status == 200
    assert resp.data == {"status": "ok", "gpu": "H100", "scaledown_window": 15}
    assert state == {"gpu": "H100", "window": 15}

    # Invalid scaledown must not partially apply the GPU change.
    resp = asyncio.run(handlers[("POST", "/comfymodal/config")](
        _Request({"gpu": "T4", "scaledown_window": 1}),
    ))
    assert resp.status == 400
    assert state == {"gpu": "H100", "window": 15}

    resp = asyncio.run(handlers[("POST", "/comfymodal/config")](
        _Request({"gpu": "not-a-gpu"}),
    ))
    assert resp.status == 400


def test_gpus_route_returns_live_list(monkeypatch, tmp_path) -> None:
    state = {"gpu": "A10", "window": 10}
    module, handlers = _load_node(monkeypatch, tmp_path, _client(state))
    seen = []
    monkeypatch.setattr(module, "get_gpu_prices", lambda force=False: (
        seen.append(force) or {
            "gpus": [{"id": "A10", "name": "Nvidia A10", "price_per_sec": 0.000275, "price_per_hour": 0.99}],
            "source": "modal.com/pricing",
            "error": "",
        }
    ))

    resp = asyncio.run(handlers[("GET", "/comfymodal/gpus")](
        SimpleNamespace(rel_url=SimpleNamespace(query={})),
    ))

    assert resp.status == 200
    assert resp.data["status"] == "ok"
    assert resp.data["gpus"][0]["id"] == "A10"
    assert seen == [False]


def _comfyapp_source(app_version="2.2.0", pinned="0.48.2", commit=COMMIT_A) -> str:
    return (
        f'COMFYAPP_VERSION = "{app_version}"\n'
        f'COMFYUI_PINNED_VERSION = "{pinned}"\n'
        f'COMFYUI_PINNED_COMMIT = "{commit}"\n'
    )


def test_version_route_reports_deployed_not_just_pinned(monkeypatch, tmp_path) -> None:
    state = {"gpu": "A10", "window": 10}
    module, handlers = _load_node(monkeypatch, tmp_path, _client(state))
    comfyapp_path = tmp_path / "comfyapp.py"
    comfyapp_path.write_text(_comfyapp_source("2.2.1", "0.49.1", COMMIT_B), encoding="utf-8")
    deployed_version = tmp_path / ".deployed_version"
    deployed_version.write_text("2.2.0", encoding="utf-8")
    deployed_pin = tmp_path / ".deployed_pin.json"
    deployed_pin.write_text(
        '{"app_version": "2.2.0", "version": "0.48.2", "commit": "' + COMMIT_A + '"}',
        encoding="utf-8",
    )
    monkeypatch.setattr(module, "_COMFYAPP_PATH", str(comfyapp_path))
    monkeypatch.setattr(module, "_DEPLOY_STATE_FILE", str(deployed_version))
    monkeypatch.setattr(module, "_DEPLOYED_PIN_FILE", str(deployed_pin))
    monkeypatch.setattr(module, "_COMFYUI_ROOT", str(tmp_path))

    async def fake_tags(force=False):
        return [{"version": "0.49.1", "tag": "v0.49.1", "commit": COMMIT_B}], ""

    monkeypatch.setattr(module, "_get_comfy_tags", fake_tags)

    resp = asyncio.run(handlers[("GET", "/comfymodal/comfyui/versions")](
        SimpleNamespace(rel_url=SimpleNamespace(query={})),
    ))

    assert resp.status == 200
    assert resp.data["modal_version"] == "0.48.2"
    assert resp.data["pinned_version"] == "0.49.1"
    assert resp.data["modal_commit"] == COMMIT_A


def test_version_install_retries_failed_deploy_instead_of_already(monkeypatch, tmp_path) -> None:
    state = {"gpu": "A10", "window": 10}
    module, handlers = _load_node(monkeypatch, tmp_path, _client(state))
    comfyapp_path = tmp_path / "comfyapp.py"
    # Pin already moved to the target commit, but the previous deploy failed.
    comfyapp_path.write_text(_comfyapp_source("2.2.1", "0.49.1", COMMIT_B), encoding="utf-8")
    deployed_version = tmp_path / ".deployed_version"
    deployed_version.write_text("2.2.0", encoding="utf-8")
    deployed_pin = tmp_path / ".deployed_pin.json"
    deployed_pin.write_text(
        '{"app_version": "2.2.0", "version": "0.48.2", "commit": "' + COMMIT_A + '"}',
        encoding="utf-8",
    )
    monkeypatch.setattr(module, "_COMFYAPP_PATH", str(comfyapp_path))
    monkeypatch.setattr(module, "_DEPLOY_STATE_FILE", str(deployed_version))
    monkeypatch.setattr(module, "_DEPLOYED_PIN_FILE", str(deployed_pin))
    monkeypatch.setattr(module, "_deploy_status", {"state": "error", "message": "boom"})

    async def fake_tags(force=False):
        return [{"version": "0.49.1", "tag": "v0.49.1", "commit": COMMIT_B}], ""

    monkeypatch.setattr(module, "_get_comfy_tags", fake_tags)
    monkeypatch.setattr(module, "resolve_commit", lambda entry: COMMIT_B)
    monkeypatch.setattr(module, "_run_deploy_background", lambda: None)

    resp = asyncio.run(handlers[("POST", "/comfymodal/comfyui/version")](
        _Request({"version": "0.49.1"}),
    ))

    assert resp.status == 200
    assert resp.data["status"] == "deploying"
    assert not resp.data.get("already")
    # Deploy state is set before the handler returns (no poll race).
    assert module._deploy_status["state"] == "deploying"
    assert 'COMFYAPP_VERSION = "2.2.2"' in comfyapp_path.read_text(encoding="utf-8")


def test_modal_toml_preserves_other_profiles_and_rejects_bad_tokens(monkeypatch, tmp_path) -> None:
    state = {"gpu": "A10", "window": 10}
    module, _handlers = _load_node(monkeypatch, tmp_path, _client(state))
    toml = tmp_path / ".modal.toml"
    toml.write_text('[work]\ntoken_id = "old"\ntoken_secret = "old"\n', encoding="utf-8")
    monkeypatch.setattr(module, "_MODAL_TOML_PATH", str(toml))

    module._write_modal_toml("ak-new", "as-secret")

    content = toml.read_text(encoding="utf-8")
    assert "[default]" in content and "[work]" in content
    assert "[work]" in content.split("[default]", 1)[1]
    with pytest.raises(ValueError):
        module._write_modal_toml('ak-"; rm -rf /', "as-secret")
