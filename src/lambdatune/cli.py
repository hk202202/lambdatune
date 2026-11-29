"""Command-line entry point."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from lambdatune import __version__
from lambdatune.models import MemoryGroup
from lambdatune.parse import InputError, normalize_architecture, parse
from lambdatune.pricing import PricingError, load_pricing
from lambdatune.render import render_json, render_table
from lambdatune.stats import summarize


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lambdatune",
        description=(
            "Read AWS Lambda REPORT log lines and summarize each function "
            "and memory size: duration percentiles, cold-start rate, memory "
            "headroom, and example cost per 1M invocations."
        ),
        epilog=(
            "examples:\n"
            "  lambdatune examples/reports.log\n"
            "  lambdatune examples/cloudwatch-billing.json --json\n"
            "  lambdatune --fail-on any < report.log\n"
            "\n"
            "Name a function with --function, a CloudWatch log group, or a\n"
            "text directive:  # function: orders-api\n"
            "                 # architecture: arm64"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="Log files. Omit them, or pass -, to read stdin.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Print a JSON document instead of a table.",
    )
    parser.add_argument(
        "--fail-on",
        choices=("over", "under", "any"),
        help=(
            "Exit 1 if a group is over-provisioned (headroom > 50%%), "
            "under-provisioned (headroom < 10%%), or either."
        ),
    )
    parser.add_argument(
        "--function",
        default="unknown",
        help="Function name used when a file does not say (default: unknown).",
    )
    parser.add_argument(
        "--arch",
        default="x86_64",
        help="Architecture used when a file does not say: x86_64 or arm64 (default: x86_64).",
    )
    parser.add_argument(
        "--pricing",
        type=Path,
        help=(
            "JSON price table to use instead of the built-in EXAMPLE "
            "us-east-1 first-tier prices. See examples/pricing.example.json."
        ),
    )
    parser.add_argument(
        "--add-init-duration",
        action="store_true",
        help=(
            "Add Init Duration on top of Billed Duration. Use this only for "
            "ZIP managed-runtime logs from before 2025-08-01, when INIT was "
            "omitted from Billed Duration. Current logs already include it."
        ),
    )
    parser.add_argument("--version", action="version", version=f"lambdatune {__version__}")
    return parser


def console_main() -> None:
    """Setuptools entry point. ``main`` returns a code so tests can call it."""

    sys.exit(main())


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        architecture = normalize_architecture(args.arch)
        pricing = load_pricing(args.pricing)
        text_parts = _read_inputs(args.paths)
        invocations = []
        for text in text_parts:
            invocations.extend(
                parse(text, function=args.function, architecture=architecture)
            )
    except (InputError, PricingError, OSError) as exc:
        print(f"lambdatune: {exc}", file=sys.stderr)
        return 2

    if not invocations:
        print("lambdatune: no REPORT lines found", file=sys.stderr)
        return 2

    groups = summarize(
        invocations,
        pricing,
        add_init_duration=args.add_init_duration,
    )
    if args.json_output:
        sys.stdout.write(
            render_json(groups, pricing, add_init_duration=args.add_init_duration)
        )
    else:
        sys.stdout.write(
            render_table(groups, pricing, add_init_duration=args.add_init_duration)
        )
    return _fail_code(groups, args.fail_on)


def _fail_code(groups: list[MemoryGroup], fail_on: str | None) -> int:
    if fail_on is None:
        return 0
    over = any(group.status == "over" for group in groups)
    under = any(group.status == "under" for group in groups)
    failed = (fail_on == "over" and over) or (fail_on == "under" and under) or (
        fail_on == "any" and (over or under)
    )
    if not failed:
        return 0
    reasons = []
    if over and fail_on in {"over", "any"}:
        reasons.append("over-provisioned")
    if under and fail_on in {"under", "any"}:
        reasons.append("under-provisioned")
    print(
        "lambdatune: failing because a group is " + " and ".join(reasons),
        file=sys.stderr,
    )
    return 1


def _read_inputs(paths: list[str]) -> list[str]:
    if not paths:
        return [_read_stdin()]
    chunks: list[str] = []
    for raw in paths:
        if raw == "-":
            chunks.append(_read_stdin())
            continue
        path = Path(raw)
        if not path.exists():
            raise InputError(f"no such file: {raw}")
        if not path.is_file():
            raise InputError(f"not a file: {raw}")
        try:
            chunks.append(path.read_text(encoding="utf-8"))
        except UnicodeDecodeError as exc:
            raise InputError(f"{raw} is not UTF-8: {exc}") from exc
    return chunks


def _read_stdin() -> str:
    stream = sys.stdin
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        try:
            reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            pass
    return stream.read()
