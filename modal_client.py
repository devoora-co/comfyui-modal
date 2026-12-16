import asyncio
import functools
import inspect
import json
import os
import tempfile

import modal

from modal_pricing import normalize_gpu

_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".modal_config.json")
_DEFAULT_GPU = "A10"
_DEFAULT_SCALEDOWN_WINDOW = 10  # seconds

_download_fn = modal.Function.from_name("comfyui", "download_model_to_volume")
_batch_download_fn = modal.Function.from_name("comfyui", "batch_download_models")
_delete_model_fn = modal.Function.from_name("comfyui", "delete_model_from_volume")
_sync_custom_nodes_fn = modal.Function.from_name("comfyui", "sync_custom_nodes_to_volume")
_get_volume_status_fn = modal.Function.from_name("comfyui", "get_volume_status")
_upload_model_fn = modal.Function.from_name("comfyui", "upload_model_to_volume")
_upload_model_chunk_fn = modal.Function.from_name("comfyui", "upload_model_chunk")
_base_cls = None

_current_gpu = _DEFAULT_GPU
_scaledown_window = _DEFAULT_SCALEDOWN_WINDOW
_api_instances = {}
_active_calls = {}


def _load_config() -> dict:
    try:
        with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_config() -> None:
    data = {"gpu": _current_gpu, "scaledown_window": _scaledown_window}
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".modal_config.", dir=os.path.dirname(_CONFIG_PATH))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_name, _CONFIG_PATH)
    except OSError:
        pass


def _load_initial_config() -> None:
    global _current_gpu, _scaledown_window
    data = _load_config()
    gpu = normalize_gpu(data.get("gpu"))
    if gpu:
        _current_gpu = gpu
    try:
        window = int(data.get("scaledown_window", _DEFAULT_SCALEDOWN_WINDOW))
        if 2 <= window <= 3600:
            _scaledown_window = window
    except (TypeError, ValueError):
        pass


_load_initial_config()


def normalize_scaledown_window(value) -> int:
    window = int(value)
    if not 2 <= window <= 3600:
        raise ValueError("scaledown_window must be between 2 and 3600 seconds")
    return window


def set_gpu(gpu: str):
    global _current_gpu
    canonical = normalize_gpu(gpu)
    if canonical:
        _current_gpu = canonical
        _save_config()


def get_gpu() -> str:
    return _current_gpu


def set_scaledown_window(seconds) -> int:
    global _scaledown_window
    window = normalize_scaledown_window(seconds)
    _scaledown_window = window
    _save_config()
    return window


def get_scaledown_window() -> int:
    return _scaledown_window


def _base():
    global _base_cls
    if _base_cls is None:
        _base_cls = modal.Cls.from_name("comfyui", "ComfyAPI")
    return _base_cls


def _api():
    key = (_current_gpu, _scaledown_window)
    if key not in _api_instances:
        cls = _base()
        if hasattr(cls, "with_options"):
            cls = cls.with_options(gpu=_current_gpu, scaledown_window=_scaledown_window)
        _api_instances[key] = cls()
    return _api_instances[key]


def clear_cache():
    """Clear cached API instance handles so subsequent requests use fresh handles."""
    _api_instances.clear()


def _modal_error_handler(func):
    """Decorator that catches common exceptions and re-raises with user-friendly messages."""
    @functools.wraps(func)
    async def wrapper(*args, **kwargs):
        try:
            return await func(*args, **kwargs)
        except TimeoutError as e:
            raise TimeoutError(
                "Modal request timed out. The container may be cold-starting (1-3 min)."
            ) from e
        except (ConnectionError, OSError) as e:
            raise ConnectionError(
                "Modal connection failed. Check your internet connection and Modal token."
            ) from e
        except Exception as e:
            if getattr(type(e), "__module__", "").startswith("modal"):
                raise RuntimeError(
                    f"Modal error: {e}. Try redeploying with the Deploy button."
                ) from e
            raise
    return wrapper


def _resolve_sync(value):
    if inspect.isawaitable(value):
        return asyncio.run(value)
    return value


def _wait_for_call(method, args, cancel_key=None):
    if not hasattr(method, "spawn"):
        return method.remote(*args)
    call = _resolve_sync(method.spawn(*args))
    if cancel_key:
        _active_calls[cancel_key] = call
    try:
        return _resolve_sync(call.get())
    finally:
        if cancel_key:
            _active_calls.pop(cancel_key, None)


@_modal_error_handler
async def run_prompt(
    workflow: dict,
    input_images: dict = None,
    required_nodes: dict = None,
    required_models: list = None,
    extra_data: dict = None,
) -> dict:
    args = [workflow, input_images or {}]
    cancel_key = None
    if extra_data:
        args.extend([required_nodes or {}, required_models or [], extra_data])
        cancel_key = extra_data.get("_modal_prompt_id")
    elif required_nodes or required_models:
        args.extend([required_nodes or {}, required_models or []])
    method = _api().run_prompt
    return await asyncio.to_thread(_wait_for_call, method, args, cancel_key)


def cancel_prompt(prompt_id: str) -> bool:
    """Cancel an in-flight Modal FunctionCall, if this process started one."""
    call = _active_calls.get(prompt_id)
    if call is None:
        return False
    try:
        try:
            _resolve_sync(call.cancel(terminate_containers=True))
        except TypeError:
            _resolve_sync(call.cancel())
        return True
    except Exception:
        return False


@_modal_error_handler
async def get_object_info() -> dict:
    return await asyncio.to_thread(lambda: _api().object_info.remote())


@_modal_error_handler
async def health_check() -> dict:
    return await asyncio.to_thread(lambda: _api().health.remote())


@_modal_error_handler
async def download_model(url: str, filename: str, save_path: str = "checkpoints", hf_token: str = "") -> dict:
    return await asyncio.to_thread(
        lambda: _download_fn.remote(url=url, filename=filename, save_path=save_path, hf_token=hf_token),
    )


@_modal_error_handler
async def batch_download_models(items: list, hf_token: str = "") -> list:
    return await asyncio.to_thread(
        lambda: _batch_download_fn.remote(items, hf_token=hf_token),
    )


@_modal_error_handler
async def delete_model(folder: str, filename: str) -> dict:
    return await asyncio.to_thread(
        lambda: _delete_model_fn.remote(folder=folder, filename=filename),
    )


@_modal_error_handler
async def sync_custom_nodes(archive_data: bytes, fingerprints: dict = None, delete: list = None) -> dict:
    return await asyncio.to_thread(
        lambda: _sync_custom_nodes_fn.remote(archive_data, fingerprints or {}, delete or []),
    )


@_modal_error_handler
async def get_sync_status() -> dict:
    return await asyncio.to_thread(
        lambda: _get_volume_status_fn.remote(),
    )


@_modal_error_handler
async def upload_model_to_volume(file_data: bytes, folder: str, filename: str) -> dict:
    return await asyncio.to_thread(
        lambda: _upload_model_fn.remote(file_data, folder, filename),
    )


@_modal_error_handler
async def upload_model_chunk(chunk_data: bytes, folder: str, filename: str, offset: int, is_last: bool) -> dict:
    return await asyncio.to_thread(
        lambda: _upload_model_chunk_fn.remote(chunk_data, folder, filename, offset, is_last),
    )
