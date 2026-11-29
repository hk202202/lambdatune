"""Percentiles, headroom flags, suggestions, and cost."""

from __future__ import annotations

import pytest

from lambdatune.models import Invocation
from lambdatune.parse import parse
from lambdatune.pricing import load_pricing
from lambdatune.stats import (
    cost_per_million,
    percentile,
    suggest_memory,
    summarize,
)
from tests.conftest import report_line


def _expect(memory_mb: int, billed_ms: float, rate: float) -> float:
    return (memory_mb / 1024) * (billed_ms / 1000) * rate * 1_000_000 + 0.20


def test_percentiles_interpolate_and_reject_empty() -> None:
    assert percentile([1, 2, 3, 4], 50) == pytest.approx(2.5)
    assert percentile([1, 2, 3, 4], 95) == pytest.approx(3.85)
    assert percentile([1, 2, 3, 4], 99) == pytest.approx(3.97)
    assert percentile([7.5], 50) == 7.5
    assert percentile([7.5], 99) == 7.5
    with pytest.raises(ValueError):
        percentile([], 50)


def test_cold_start_rate_and_group_order() -> None:
    text = "\n".join(
        [
            "# function: zeta",
            report_line(request_id="z", memory=256, used=100, init=50),
            "# function: alpha",
            "# architecture: x86_64",
            report_line(request_id="a256", memory=256, used=80),
            "# function: alpha",
            "# architecture: arm64",
            report_line(request_id="arm", memory=128, used=40),
            "# function: alpha",
            "# architecture: x86_64",
            report_line(request_id="a128-warm", memory=128, used=30),
            report_line(request_id="a128-cold", memory=128, used=35, init=10),
            "# function: beta",
            report_line(request_id="b", memory=128, used=20),
        ]
    )
    groups = summarize(parse(text), load_pricing())
    keys = [(g.function, g.memory_size_mb, g.architecture) for g in groups]
    assert keys == [
        ("alpha", 128, "arm64"),
        ("alpha", 128, "x86_64"),
        ("alpha", 256, "x86_64"),
        ("beta", 128, "x86_64"),
        ("zeta", 256, "x86_64"),
    ]
    alpha_small = groups[1]
    assert alpha_small.invocations == 2
    assert alpha_small.cold_starts == 1
    assert alpha_small.cold_start_rate == pytest.approx(0.5)
    assert alpha_small.peak_memory_used_mb == 35


def test_headroom_thresholds_include_the_boundaries() -> None:
    pricing = load_pricing()

    def status(used: int) -> str:
        text = report_line(memory=200, used=used)
        return summarize(parse(text), pricing)[0].status

    # Exactly 50% and exactly 10% are inside the ok band.
    assert status(100) == "ok"
    assert status(180) == "ok"
    assert status(99) == "over"
    assert status(181) == "under"

    over = summarize(parse(report_line(memory=1024, used=180)), pricing)[0]
    assert over.headroom == pytest.approx((1024 - 180) / 1024)
    assert over.status == "over"
    under = summarize(parse(report_line(memory=256, used=240)), pricing)[0]
    assert under.headroom == pytest.approx(0.0625)
    assert under.status == "under"


def test_suggestion_targets_twenty_percent_and_clamps() -> None:
    assert suggest_memory(200) == (250, False)
    assert suggest_memory(201) == (252, False)
    assert suggest_memory(180) == (225, False)
    assert suggest_memory(240) == (300, False)
    assert suggest_memory(400) == (500, False)
    assert suggest_memory(40) == (128, True)
    assert suggest_memory(10) == (128, True)
    assert suggest_memory(8192) == (10240, False)
    assert suggest_memory(8193) == (10240, True)
    assert suggest_memory(9000) == (10240, True)

    clamped = summarize(parse(report_line(memory=128, used=40)), load_pricing())[0]
    assert clamped.status == "over"
    assert clamped.suggested_memory_mb == 128
    assert clamped.suggestion_clamped is True
    assert clamped.cost_delta_per_million_usd == pytest.approx(0)


def test_cost_uses_mean_billed_duration_and_request_price() -> None:
    rate = 0.0000166667
    text = "\n".join(
        [
            report_line(request_id="a", duration=10, billed=100, memory=128, used=64),
            report_line(request_id="b", duration=90, billed=300, memory=128, used=70),
        ]
    )
    group = summarize(parse(text), load_pricing())[0]
    assert group.duration_p50_ms == pytest.approx(50)
    assert group.billed_duration_mean_ms == pytest.approx(200)
    assert group.cost_per_million_usd == pytest.approx(_expect(128, 200, rate))
    # p50 duration is 50ms; cost must follow billed duration instead.
    assert group.cost_per_million_usd != pytest.approx(_expect(128, 50, rate))


def test_arm64_costs_less_than_x86_at_the_same_duration() -> None:
    x86 = 0.0000166667
    arm = 0.0000133334
    assert cost_per_million(128, 100, x86, 0.20) == pytest.approx(0.40833375)
    assert cost_per_million(128, 100, arm, 0.20) == pytest.approx(0.3666675)

    line = report_line(duration=10, billed=100, memory=128, used=64)
    pricing = load_pricing()
    x86_cost = summarize(parse(line, architecture="x86"), pricing)[0].cost_per_million_usd
    arm_cost = summarize(parse(line, architecture="arm64"), pricing)[0].cost_per_million_usd
    assert x86_cost == pytest.approx(0.40833375)
    assert arm_cost == pytest.approx(0.3666675)
    assert arm_cost < x86_cost


def test_init_duration_is_not_added_unless_legacy_flag_is_set() -> None:
    # Billed Duration already includes the 200ms init. Adding it again would bill 500ms.
    modern = report_line(
        duration=100, billed=300, memory=128, used=64, init=200
    )
    pricing = load_pricing()
    rate = pricing.gb_second_usd["x86_64"]
    group = summarize(parse(modern), pricing)[0]
    assert group.cold_start_rate == pytest.approx(1)
    assert group.billed_duration_mean_ms == pytest.approx(300)
    assert group.cost_per_million_usd == pytest.approx(_expect(128, 300, rate))

    legacy = "\n".join(
        [
            report_line(request_id="warm", duration=80, billed=100, memory=128, used=40),
            report_line(
                request_id="cold",
                duration=80,
                billed=100,
                memory=128,
                used=40,
                init=400,
            ),
        ]
    )
    rows = parse(legacy)
    plain = summarize(rows, pricing)[0]
    extra = summarize(rows, pricing, add_init_duration=True)[0]
    assert plain.billed_duration_mean_ms == pytest.approx(100)
    assert extra.billed_duration_mean_ms == pytest.approx(300)
    assert extra.cost_per_million_usd > plain.cost_per_million_usd
    assert extra.cost_per_million_usd == pytest.approx(_expect(128, 300, rate))


def test_cost_delta_shrinks_when_the_suggestion_is_smaller() -> None:
    pricing = load_pricing()
    rate = pricing.gb_second_usd["x86_64"]
    group = summarize(
        parse(report_line(duration=50, billed=100, memory=1024, used=180)),
        pricing,
    )[0]
    assert group.suggested_memory_mb == 225
    assert group.cost_per_million_usd == pytest.approx(_expect(1024, 100, rate))
    assert group.suggested_cost_per_million_usd == pytest.approx(_expect(225, 100, rate))
    assert group.cost_delta_per_million_usd == pytest.approx(
        group.suggested_cost_per_million_usd - group.cost_per_million_usd
    )
    assert group.cost_delta_per_million_usd < 0

    under = summarize(
        parse(report_line(duration=50, billed=100, memory=256, used=240)),
        pricing,
    )[0]
    assert under.suggested_memory_mb == 300
    assert under.cost_delta_per_million_usd > 0


def test_invocation_helpers_match_the_summary() -> None:
    row = Invocation(
        function="fn",
        architecture="x86_64",
        request_id="r",
        duration_ms=1,
        billed_duration_ms=2,
        memory_size_mb=128,
        max_memory_used_mb=64,
        init_duration_ms=None,
    )
    assert row.cold_start is False
    priced = summarize([row], load_pricing())[0]
    body = priced.to_dict()
    assert body["duration_ms"]["p50"] == pytest.approx(1)
    assert body["status"] == "ok"
