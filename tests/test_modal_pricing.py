"""Live Modal GPU price parsing and fallback."""
from __future__ import annotations

import modal_pricing


def test_parse_gpu_prices_reads_sr_only_values() -> None:
    page = """
    <li class="flex items-center justify-between gap-4"><span class="a">Nvidia B300</span>
      <span class="sr-only">0.002497</span> / sec</li>
    <li class="flex items-center justify-between gap-4"><span class="a">Nvidia A10</span>
      <span class="sr-only">0.000275</span> / sec</li>
    <li class="flex items-center justify-between gap-4"><span class="a">CPU</span>
      <span class="sr-only">0.0000131</span> / sec</li>
    """

    gpus = modal_pricing.parse_gpu_prices(page)

    assert [(g["id"], g["price_per_sec"]) for g in gpus] == [
        ("A10", 0.000275),
        ("B300", 0.002497),
    ]
    assert gpus[0]["price_per_hour"] == 0.99


def test_normalize_gpu_aliases() -> None:
    assert modal_pricing.normalize_gpu("a10g") == "A10"
    assert modal_pricing.normalize_gpu("a100") == "A100-40GB"
    assert modal_pricing.normalize_gpu("h100") == "H100"
    assert modal_pricing.normalize_gpu("bogus") is None


def test_get_gpu_prices_falls_back_when_fetch_fails() -> None:
    def fail(timeout):
        raise OSError("offline")

    modal_pricing._cache.update({"at": 0.0, "gpus": None, "error": ""})
    result = modal_pricing.get_gpu_prices(force=True, fetch_page=fail)

    assert result["source"] == "fallback"
    assert result["error"] == "offline"
    assert {g["id"] for g in result["gpus"]} >= {"T4", "A10", "H100"}
