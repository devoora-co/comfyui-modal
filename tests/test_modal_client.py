"""Local Modal client config, dynamic GPU options and error mapping."""
from __future__ import annotations

import asyncio
import importlib.util
import pathlib
import sys
from types import ModuleType, SimpleNamespace

import pytest


class _FakeOptions:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


def _load_client(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    calls = []

    class FakeClsHandle:
        def with_options(self, **kwargs):
            calls.append(("with_options", kwargs))
            return self

        def __call__(self):
            return SimpleNamespace(run_prompt=SimpleNamespace(remote=lambda *a, **k: {"args": a, "kwargs": k}))

    class FakeFunction:
        def __init__(self, name):
            self.name = name

        def remote(self, *args, **kwargs):
            return {"function": self.name, "args": args, "kwargs": kwargs}

        def starmap(self, args, return_exceptions=False):
            return []

        def __getattr__(self, item):
            return lambda *a, **k: None

    fake_modal = ModuleType("modal")
    fake_modal.Function = SimpleNamespace(from_name=lambda app, name: FakeFunction(name))
    fake_modal.Cls = SimpleNamespace(from_name=lambda app, name: FakeClsHandle())
    monkeypatch.setitem(sys.modules, "modal", fake_modal)

    module_path = pathlib.Path(__file__).resolve().parent.parent / "modal_client.py"
    spec = importlib.util.spec_from_file_location("modal_client_under_test", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "path", [str(module_path.parent)] + sys.path)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_CONFIG_PATH", str(tmp_path / "config.json"))
    module._api_instances.clear()
    module._current_gpu = "A10"
    module._scaledown_window = 10
    module._calls = calls
    return module


def test_config_validation_and_persistence(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    client = _load_client(monkeypatch, tmp_path)

    client.set_gpu("a10g")
    assert client.get_gpu() == "A10"
    assert client.set_scaledown_window("10") == 10
    assert client.get_scaledown_window() == 10

    with pytest.raises(ValueError):
        client.set_scaledown_window(1)
    with pytest.raises(ValueError):
        client.set_scaledown_window(3601)

    assert '"scaledown_window": 10' in pathlib.Path(client._CONFIG_PATH).read_text(encoding="utf-8")


def test_api_uses_dynamic_gpu_and_scaledown_window(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    client = _load_client(monkeypatch, tmp_path)
    client.set_gpu("H100")
    client.set_scaledown_window(10)

    client._api()

    assert ("with_options", {"gpu": "H100", "scaledown_window": 10}) in client._calls


def test_timeout_is_not_reported_as_connection_error(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    client = _load_client(monkeypatch, tmp_path)

    @client._modal_error_handler
    async def fail():
        raise TimeoutError("boom")

    with pytest.raises(TimeoutError, match="may be cold-starting"):
        asyncio.run(fail())


def test_spawn_call_tracks_and_cancels(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    client = _load_client(monkeypatch, tmp_path)

    class FakeCall:
        def __init__(self):
            self.cancelled = False

        def get(self):
            return {"ok": True}

        def cancel(self, terminate_containers: bool = False):
            self.cancelled = terminate_containers
            return None

    call = FakeCall()

    class Method:
        def spawn(self, *args):
            return call

    result = client._wait_for_call(Method(), ["a"], cancel_key="prompt-1")
    assert result == {"ok": True}
    # The call is unregistered once it finishes; simulate an in-flight call for cancel.
    client._active_calls["prompt-1"] = call
    assert client.cancel_prompt("prompt-1") is True
    assert call.cancelled is True
    assert client.cancel_prompt("missing") is False
