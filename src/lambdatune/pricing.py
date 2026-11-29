"""Load the editable Lambda price table.

The shipped numbers are example us-east-1 first-tier list prices. Edit the
JSON and pass it with ``--pricing``. Nothing here calls AWS.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


class PricingError(ValueError):
    """The price table is missing a field or has a bad value."""


@dataclass(frozen=True)
class Pricing:
    request_usd_per_million: float
    gb_second_usd: dict[str, float]
    description: str
    example: bool
    region: str
    currency: str
    source: str

    def rate(self, architecture: str) -> float:
        try:
            return self.gb_second_usd[architecture]
        except KeyError as exc:
            known = ", ".join(sorted(self.gb_second_usd))
            raise PricingError(
                f"no GB-second price for architecture {architecture!r} "
                f"(table has {known})"
            ) from exc

    def to_dict(self) -> dict[str, object]:
        return {
            "example": self.example,
            "region": self.region,
            "currency": self.currency,
            "description": self.description,
            "source": self.source,
            "request_usd_per_million": self.request_usd_per_million,
            "gb_second_usd": dict(self.gb_second_usd),
        }


def default_pricing_path() -> Path:
    return Path(__file__).resolve().parent / "data" / "pricing.example.json"


def load_pricing(path: Path | None = None) -> Pricing:
    pricing_path = path if path is not None else default_pricing_path()
    source = str(pricing_path) if path is not None else "built-in example (us-east-1 first tier)"
    try:
        raw = pricing_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PricingError(f"cannot read pricing file {pricing_path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PricingError(f"pricing file {pricing_path} is not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise PricingError(f"pricing file {pricing_path} must be a JSON object")
    return _from_dict(data, source=source)


def _from_dict(data: dict[str, object], source: str) -> Pricing:
    try:
        request = data["request_usd_per_million"]
        rates = data["gb_second_usd"]
    except KeyError as exc:
        raise PricingError(
            "pricing file needs request_usd_per_million and gb_second_usd"
        ) from exc
    if not isinstance(rates, dict) or not rates:
        raise PricingError("gb_second_usd must be an object of architecture prices")
    parsed_rates: dict[str, float] = {}
    for name, value in rates.items():
        arch = _canonical_arch(str(name))
        parsed_rates[arch] = _positive(value, f"gb_second_usd.{name}")
    for required in ("x86_64", "arm64"):
        if required not in parsed_rates:
            raise PricingError(f"gb_second_usd is missing {required}")
    description = data.get("description", "")
    if not isinstance(description, str):
        raise PricingError("description must be a string")
    region = data.get("region", "")
    if not isinstance(region, str):
        raise PricingError("region must be a string")
    currency = data.get("currency", "USD")
    if not isinstance(currency, str):
        raise PricingError("currency must be a string")
    example = data.get("example", True)
    if not isinstance(example, bool):
        raise PricingError("example must be a boolean")
    return Pricing(
        request_usd_per_million=_positive(request, "request_usd_per_million"),
        gb_second_usd=parsed_rates,
        description=description,
        example=example,
        region=region,
        currency=currency,
        source=source,
    )


def _positive(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PricingError(f"{label} must be a number")
    number = float(value)
    if number < 0:
        raise PricingError(f"{label} must be >= 0")
    return number


def _canonical_arch(name: str) -> str:
    key = name.strip().lower().replace("-", "_")
    if key in {"x86", "x86_64", "amd64"}:
        return "x86_64"
    if key in {"arm", "arm64", "aarch64", "graviton"}:
        return "arm64"
    raise PricingError(
        f"unknown architecture {name!r} (expected x86_64 or arm64)"
    )
