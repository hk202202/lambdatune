"""The shipped price table is an example, and custom tables load."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lambdatune.pricing import PricingError, default_pricing_path, load_pricing

ROOT = Path(__file__).resolve().parents[1]


def test_builtin_prices_are_marked_as_examples() -> None:
    pricing = load_pricing()
    assert pricing.example is True
    assert pricing.source.startswith("built-in example")
    assert "EXAMPLE" in pricing.description
    assert "aws.amazon.com/lambda/pricing" in pricing.description
    assert pricing.region == "us-east-1"
    assert pricing.currency == "USD"
    assert pricing.request_usd_per_million == 0.20
    assert pricing.gb_second_usd == {
        "x86_64": 0.0000166667,
        "arm64": 0.0000133334,
    }
    shipped = (ROOT / "examples" / "pricing.example.json").read_text(encoding="utf-8")
    assert shipped == default_pricing_path().read_text(encoding="utf-8")


def test_custom_pricing_file_and_rejections(tmp_path: Path) -> None:
    path = tmp_path / "prices.json"
    path.write_text(
        json.dumps(
            {
                "example": False,
                "region": "eu-west-1",
                "currency": "USD",
                "description": "team override",
                "request_usd_per_million": 0.20,
                "gb_second_usd": {"x86": 0.001, "aarch64": 0.0005},
            }
        ),
        encoding="utf-8",
    )
    pricing = load_pricing(path)
    assert pricing.example is False
    assert pricing.region == "eu-west-1"
    assert pricing.gb_second_usd["x86_64"] == pytest.approx(0.001)
    assert pricing.gb_second_usd["arm64"] == pytest.approx(0.0005)
    assert pricing.rate("x86_64") == pytest.approx(0.001)

    broken = tmp_path / "broken.json"
    broken.write_text("[]", encoding="utf-8")
    with pytest.raises(PricingError):
        load_pricing(broken)

    missing_arm = tmp_path / "x86-only.json"
    missing_arm.write_text(
        json.dumps(
            {
                "request_usd_per_million": 0.2,
                "gb_second_usd": {"x86_64": 0.001},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(PricingError):
        load_pricing(missing_arm)

    with pytest.raises(PricingError):
        load_pricing(tmp_path / "nope.json")
