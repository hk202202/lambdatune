"""Text table and JSON renderers."""

from __future__ import annotations

import json

from lambdatune import __version__
from lambdatune.models import MemoryGroup
from lambdatune.pricing import Pricing
from lambdatune.stats import OVER_HEADROOM, TARGET_HEADROOM, UNDER_HEADROOM

_HEADERS = (
    "FUNCTION",
    "ARCH",
    "MB",
    "N",
    "COLD",
    "P50",
    "P95",
    "P99",
    "BILLED",
    "PEAK",
    "HEADROOM",
    "STATUS",
    "SUGGEST",
    "$/1M",
    "DELTA",
)


def render_table(
    groups: list[MemoryGroup],
    pricing: Pricing,
    *,
    add_init_duration: bool,
) -> str:
    rows = [_row(group) for group in groups]
    widths = [len(header) for header in _HEADERS]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def format_row(cells: tuple[str, ...]) -> str:
        padded = []
        for index, cell in enumerate(cells):
            # Names and the status word read better flush left. Numbers stay right.
            if index in {0, 1, 11}:
                padded.append(cell.ljust(widths[index]))
            else:
                padded.append(cell.rjust(widths[index]))
        return "  ".join(padded)

    lines = [
        f"lambdatune {__version__}",
        _price_banner(pricing),
        _duration_banner(add_init_duration),
        "",
        format_row(_HEADERS),
        format_row(tuple("-" * width for width in widths)),
    ]
    lines.extend(format_row(row) for row in rows)
    lines.append("")
    lines.append(_summary_line(groups))
    lines.append(
        "Suggested memory is ceil(peak Max Memory Used / 0.80), clamped to "
        "128-10240 MB, so the peak sits at about 80% of the new size (20% headroom)."
    )
    lines.append(
        "Headroom = (Memory Size - peak Max Memory Used) / Memory Size. "
        f"over is headroom > {OVER_HEADROOM:.0%}; "
        f"under is headroom < {UNDER_HEADROOM:.0%}."
    )
    if any(group.suggestion_clamped for group in groups):
        lines.append(
            "* suggestion clamped to the 128 MB minimum or the 10240 MB maximum."
        )
    lines.append(
        "$/1M is the example list price of one million invocations: "
        "mean BILLED milliseconds at the configured memory, plus the request price. "
        "The free tier is not subtracted. "
        "DELTA is the suggestion minus the current price if billed duration stays the same."
    )
    return "\n".join(lines) + "\n"


def render_json(
    groups: list[MemoryGroup],
    pricing: Pricing,
    *,
    add_init_duration: bool,
) -> str:
    over = sum(1 for group in groups if group.status == "over")
    under = sum(1 for group in groups if group.status == "under")
    ok = sum(1 for group in groups if group.status == "ok")
    payload = {
        "version": __version__,
        "prices_are_examples": pricing.example,
        "pricing": pricing.to_dict(),
        "assumptions": {
            "duration_model": "billed duration held constant when pricing the suggestion",
            "init_duration": (
                "added on top of billed duration (legacy ZIP managed-runtime logs from before 2025-08-01)"
                if add_init_duration
                else "included in Billed Duration (Lambda billing on and after 2025-08-01); not added again"
            ),
            "headroom_basis": "peak Max Memory Used",
            "headroom_target": TARGET_HEADROOM,
            "over_provisioned_above": OVER_HEADROOM,
            "under_provisioned_below": UNDER_HEADROOM,
            "free_tier": "not subtracted",
            "currency": pricing.currency,
        },
        "functions": [group.to_dict() for group in groups],
        "summary": {
            "groups": len(groups),
            "over_provisioned": over,
            "under_provisioned": under,
            "ok": ok,
        },
    }
    return json.dumps(payload, indent=2) + "\n"


def _row(group: MemoryGroup) -> tuple[str, ...]:
    suggest = str(group.suggested_memory_mb)
    if group.suggestion_clamped:
        suggest += "*"
    return (
        group.function,
        group.architecture,
        str(group.memory_size_mb),
        str(group.invocations),
        f"{group.cold_start_rate * 100:.1f}%",
        f"{group.duration_p50_ms:.2f}",
        f"{group.duration_p95_ms:.2f}",
        f"{group.duration_p99_ms:.2f}",
        f"{group.billed_duration_mean_ms:.2f}",
        str(group.peak_memory_used_mb),
        f"{group.headroom * 100:.2f}%",
        group.status,
        suggest,
        f"{group.cost_per_million_usd:.4f}",
        _delta(group.cost_delta_per_million_usd),
    )


def _delta(value: float) -> str:
    if round(value, 4) == 0:
        return "0.0000"
    return f"{value:+.4f}"


def _summary_line(groups: list[MemoryGroup]) -> str:
    over = sum(1 for group in groups if group.status == "over")
    under = sum(1 for group in groups if group.status == "under")
    ok = sum(1 for group in groups if group.status == "ok")
    noun = "group" if len(groups) == 1 else "groups"
    return (
        f"{len(groups)} {noun}: {over} over-provisioned, "
        f"{under} under-provisioned, {ok} ok."
    )


def _price_banner(pricing: Pricing) -> str:
    label = "EXAMPLE " if pricing.example else ""
    where = pricing.region or "configured region"
    return (
        f"Prices are {label}{where} list prices ({pricing.currency}). "
        "Verify at https://aws.amazon.com/lambda/pricing/ before use."
    )


def _duration_banner(add_init_duration: bool) -> str:
    if add_init_duration:
        return (
            "Init Duration is added on top of Billed Duration "
            "(legacy logs from before 2025-08-01)."
        )
    return (
        "Cost uses Billed Duration as written. On current Lambda billing that "
        "already includes Init Duration, so init time is not added again."
    )
