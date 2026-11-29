"""Percentiles, headroom, and per-group cost."""

from __future__ import annotations

import math
from collections import defaultdict
from fractions import Fraction

from lambdatune.models import Invocation, MemoryGroup
from lambdatune.parse import MAX_MEMORY_MB, MIN_MEMORY_MB
from lambdatune.pricing import Pricing

# Headroom is unused configured memory. These cuts are part of the v0.1 contract.
OVER_HEADROOM = 0.50
UNDER_HEADROOM = 0.10
TARGET_HEADROOM = 0.20


def percentile(values: list[float], percent: float) -> float:
    """Linear percentile, matching the common numpy default.

    ``percent`` is in the 0–100 range. One sample returns that sample.
    """

    if not values:
        raise ValueError("percentile of an empty series")
    if percent < 0 or percent > 100:
        raise ValueError("percent must be between 0 and 100")
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (percent / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    weight = rank - low
    return ordered[low] * (1.0 - weight) + ordered[high] * weight


def suggest_memory(peak_mb: int, target_headroom: float = TARGET_HEADROOM) -> tuple[int, bool]:
    """Smallest Lambda memory size with about ``target_headroom`` unused.

    Returns ``(megabytes, clamped)``. Clamped is true when the 20% target
    falls outside 128–10240 MB and the suggestion was pulled back in range.
    """

    if peak_mb < 0:
        raise ValueError("peak memory must be >= 0")
    free = Fraction(target_headroom).limit_denominator(10_000)
    used = Fraction(1) - free
    if used <= 0:
        raise ValueError("target headroom must be < 1")
    raw = int(math.ceil(Fraction(peak_mb) / used))
    clamped = raw < MIN_MEMORY_MB or raw > MAX_MEMORY_MB
    sized = min(MAX_MEMORY_MB, max(MIN_MEMORY_MB, raw))
    return sized, clamped


def status_for(headroom: float) -> str:
    if headroom > OVER_HEADROOM:
        return "over"
    if headroom < UNDER_HEADROOM:
        return "under"
    return "ok"


def cost_per_million(
    memory_mb: int,
    mean_billed_ms: float,
    gb_second_usd: float,
    request_usd_per_million: float,
) -> float:
    """List-price USD per 1,000,000 invocations at a constant billed duration.

    ``mean_billed_ms`` is the average REPORT ``Billed Duration``. Since the
    2025-08-01 billing change that field already includes Init Duration, so
    this function does not add init time again.
    """

    gb_seconds = (memory_mb / 1024.0) * (mean_billed_ms / 1000.0)
    return gb_seconds * gb_second_usd * 1_000_000.0 + request_usd_per_million


def summarize(
    invocations: list[Invocation],
    pricing: Pricing,
    *,
    add_init_duration: bool = False,
) -> list[MemoryGroup]:
    """Group by function, architecture, and configured memory size."""

    buckets: dict[tuple[str, str, int], list[Invocation]] = defaultdict(list)
    for invocation in invocations:
        key = (invocation.function, invocation.architecture, invocation.memory_size_mb)
        buckets[key].append(invocation)

    groups: list[MemoryGroup] = []
    order = sorted(buckets, key=lambda key: (key[0], key[2], key[1]))
    for key in order:
        groups.append(
            _summarize_bucket(
                buckets[key],
                pricing,
                add_init_duration=add_init_duration,
            )
        )
    return groups


def _summarize_bucket(
    rows: list[Invocation],
    pricing: Pricing,
    *,
    add_init_duration: bool,
) -> MemoryGroup:
    count = len(rows)
    cold = sum(1 for row in rows if row.cold_start)
    durations = [row.duration_ms for row in rows]
    billed = [row.billed_duration_ms for row in rows]
    mean_billed = sum(billed) / count
    if add_init_duration:
        mean_billed += sum(row.init_duration_ms or 0.0 for row in rows) / count
    peak = max(row.max_memory_used_mb for row in rows)
    memory_mb = rows[0].memory_size_mb
    headroom = (memory_mb - peak) / memory_mb
    suggested, clamped = suggest_memory(peak)
    rate = pricing.rate(rows[0].architecture)
    current = cost_per_million(
        memory_mb, mean_billed, rate, pricing.request_usd_per_million
    )
    suggested_cost = cost_per_million(
        suggested, mean_billed, rate, pricing.request_usd_per_million
    )
    return MemoryGroup(
        function=rows[0].function,
        architecture=rows[0].architecture,
        memory_size_mb=memory_mb,
        invocations=count,
        cold_starts=cold,
        cold_start_rate=cold / count,
        duration_p50_ms=percentile(durations, 50),
        duration_p95_ms=percentile(durations, 95),
        duration_p99_ms=percentile(durations, 99),
        billed_duration_mean_ms=mean_billed,
        peak_memory_used_mb=peak,
        headroom=headroom,
        status=status_for(headroom),
        suggested_memory_mb=suggested,
        suggestion_clamped=clamped,
        cost_per_million_usd=current,
        suggested_cost_per_million_usd=suggested_cost,
        cost_delta_per_million_usd=suggested_cost - current,
    )
