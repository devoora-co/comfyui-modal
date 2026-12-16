"""Live GPU list and prices from modal.com/pricing.

Modal has no public pricing JSON API, so parse the visible GPU rows in the
pricing page. Results are cached briefly; a baked-in snapshot is returned only
when the page cannot be fetched.
"""
from __future__ import annotations

import html
import re
import time
import urllib.request

PRICING_URL = "https://modal.com/pricing"
_CACHE_TTL = 3600.0

# Pricing-page display name -> the GPU string accepted by Modal.
_DISPLAY_TO_GPU = {
    "nvidia b300": "B300",
    "nvidia b200": "B200",
    "nvidia h200 sxm": "H200",
    "nvidia h100 sxm5": "H100",
    "nvidia rtx pro 6000": "RTX-PRO-6000",
    "nvidia a100, 80 gb": "A100-80GB",
    "nvidia a100, 40 gb": "A100-40GB",
    "nvidia l40s": "L40S",
    "nvidia a10": "A10",
    "nvidia l4": "L4",
    "nvidia t4": "T4",
}

_LEGACY_GPU_ALIASES = {
    "a10g": "A10",
    "a100": "A100-40GB",
    "a100-40": "A100-40GB",
    "a100-80": "A100-80GB",
    "rtx-pro6000": "RTX-PRO-6000",
}

# Snapshot of https://modal.com/pricing (USD per GPU-second) for offline fallback.
FALLBACK_GPU_PRICES = [
    {"id": "B300", "name": "Nvidia B300", "price_per_sec": 0.002497},
    {"id": "B200", "name": "Nvidia B200", "price_per_sec": 0.002081},
    {"id": "H200", "name": "Nvidia H200 SXM", "price_per_sec": 0.001386},
    {"id": "H100", "name": "Nvidia H100 SXM5", "price_per_sec": 0.001192},
    {"id": "RTX-PRO-6000", "name": "Nvidia RTX PRO 6000", "price_per_sec": 0.000942},
    {"id": "A100-80GB", "name": "Nvidia A100, 80 GB", "price_per_sec": 0.000747},
    {"id": "A100-40GB", "name": "Nvidia A100, 40 GB", "price_per_sec": 0.000608},
    {"id": "L40S", "name": "Nvidia L40S", "price_per_sec": 0.000553},
    {"id": "A10", "name": "Nvidia A10", "price_per_sec": 0.000275},
    {"id": "L4", "name": "Nvidia L4", "price_per_sec": 0.000206},
    {"id": "T4", "name": "Nvidia T4", "price_per_sec": 0.000150},
]

_ROW_RE = re.compile(
    r'<li class="flex items-center justify-between gap-4">'
    r'<span class="[^"]*">(Nvidia [^<]+)</span>'
    r'.*?<span class="sr-only">([\d.]+)</span>',
    re.S,
)

_cache: dict = {"at": 0.0, "gpus": None, "error": ""}


def normalize_gpu(value: object) -> str | None:
    """Return a canonical Modal GPU string, or None when unknown."""
    text = str(value or "").strip()
    if not text:
        return None
    key = text.lower()
    if key in _LEGACY_GPU_ALIASES:
        return _LEGACY_GPU_ALIASES[key]
    known = {g["id"] for g in FALLBACK_GPU_PRICES}
    for known_id in known:
        if known_id.lower() == key:
            return known_id
    return None


def parse_gpu_prices(page: str) -> list[dict]:
    """Extract [{id, name, price_per_sec, price_per_hour}] from pricing HTML."""
    found: dict[str, dict] = {}
    for name, price in _ROW_RE.findall(page or ""):
        display = html.unescape(name).strip()
        gpu_id = _DISPLAY_TO_GPU.get(display.lower())
        if not gpu_id:
            continue
        per_sec = float(price)
        found[gpu_id] = {
            "id": gpu_id,
            "name": display,
            "price_per_sec": per_sec,
            "price_per_hour": round(per_sec * 3600, 3),
        }
    return sorted(found.values(), key=lambda g: g["price_per_sec"])


def _fetch_page(timeout: float) -> str:
    request = urllib.request.Request(
        PRICING_URL,
        headers={"User-Agent": "comfyui-modal", "Accept": "text/html"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def get_gpu_prices(force: bool = False, fetch_page=_fetch_page) -> dict:
    """Return {gpus, source, error}; source is 'modal.com/pricing' or 'fallback'."""
    now = time.time()
    if not force and _cache["gpus"] is not None and now - _cache["at"] < _CACHE_TTL:
        return {"gpus": _cache["gpus"], "source": _cache.get("source", PRICING_URL), "error": _cache["error"]}
    try:
        gpus = parse_gpu_prices(fetch_page(timeout=15))
        if not gpus:
            raise ValueError("no GPU prices found on pricing page")
        _cache.update({"at": now, "gpus": gpus, "source": PRICING_URL, "error": ""})
        return {"gpus": gpus, "source": PRICING_URL, "error": ""}
    except Exception as e:
        fallback = [
            {
                "id": g["id"],
                "name": g["name"],
                "price_per_sec": g["price_per_sec"],
                "price_per_hour": round(g["price_per_sec"] * 3600, 3),
            }
            for g in sorted(FALLBACK_GPU_PRICES, key=lambda g: g["price_per_sec"])
        ]
        _cache.update({"at": now, "gpus": fallback, "source": "fallback", "error": str(e)})
        return {"gpus": fallback, "source": "fallback", "error": str(e)}
