"""CLI table, JSON, exit codes, and the sample logs."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from lambdatune.cli import console_main, main
from tests.conftest import report_line

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = [
    str(ROOT / "examples" / "reports.log"),
    str(ROOT / "examples" / "cloudwatch-billing.json"),
    str(ROOT / "examples" / "healthcheck.jsonl"),
]


def _write(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def test_table_and_json_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _write(
        tmp_path,
        "fn.log",
        "# function: orders-api\n" + report_line(memory=1024, used=180, billed=100),
    )
    assert main([str(path)]) == 0
    table = capsys.readouterr().out
    assert "orders-api" in table
    assert "EXAMPLE" in table
    assert "over" in table
    assert "225" in table
    assert "https://aws.amazon.com/lambda/pricing/" in table

    assert main([str(path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["version"] == "0.1.0"
    assert payload["prices_are_examples"] is True
    assert payload["assumptions"]["headroom_target"] == 0.20
    assert payload["assumptions"]["over_provisioned_above"] == 0.50
    assert payload["assumptions"]["under_provisioned_below"] == 0.10
    assert payload["assumptions"]["free_tier"] == "not subtracted"
    row = payload["functions"][0]
    assert row["function"] == "orders-api"
    assert row["status"] == "over"
    assert row["suggested_memory_mb"] == 225
    assert row["peak_memory_used_mb"] == 180
    assert payload["summary"] == {
        "groups": 1,
        "over_provisioned": 1,
        "under_provisioned": 0,
        "ok": 0,
    }


def test_fail_on_over_under_and_any(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    over = _write(tmp_path, "over.log", report_line(memory=1024, used=180))
    under = _write(tmp_path, "under.log", report_line(memory=256, used=240))
    ok = _write(tmp_path, "ok.log", report_line(memory=512, used=400))

    assert main([str(over), "--fail-on", "over"]) == 1
    failed = capsys.readouterr()
    assert "over" in failed.out
    assert "over-provisioned" in failed.err

    assert main([str(under), "--fail-on", "over"]) == 0
    assert main([str(over), "--fail-on", "under"]) == 0
    assert main([str(under), "--fail-on", "under"]) == 1
    assert "under-provisioned" in capsys.readouterr().err

    assert main([str(ok), "--fail-on", "any"]) == 0
    capsys.readouterr()
    assert main([str(over), "--fail-on", "any", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["functions"][0]["status"] == "over"

    assert main([str(over), str(under), "--fail-on", "any"]) == 1
    both = capsys.readouterr()
    assert "over-provisioned and under-provisioned" in both.err


def test_stdin_function_arch_and_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO("# function: from-file\n" + report_line(memory=128, used=40)),
    )
    assert main(["--json", "--function", "from-flag"]) == 0
    payload = json.loads(capsys.readouterr().out)
    # A directive in the stream wins over --function.
    assert payload["functions"][0]["function"] == "from-file"

    path = _write(tmp_path, "unnamed.log", report_line(memory=128, used=40, billed=100))
    assert main([str(path), "--function", "from-flag", "--arch", "arm64", "--json"]) == 0
    named = json.loads(capsys.readouterr().out)["functions"][0]
    assert named["function"] == "from-flag"
    assert named["architecture"] == "arm64"
    assert named["suggestion_clamped"] is True

    monkeypatch.setattr("sys.argv", ["lambdatune", "--version"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 0

    monkeypatch.setattr("sys.argv", ["lambdatune", str(path), "--fail-on", "over"])
    with pytest.raises(SystemExit) as exc:
        console_main()
    assert exc.value.code == 1


def test_dash_reads_stdin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(report_line(memory=256, used=240)),
    )
    assert main(["-", "--fail-on", "under"]) == 1
    captured = capsys.readouterr()
    assert "under" in captured.out
    assert "under-provisioned" in captured.err


def test_input_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(tmp_path / "missing.log")]) == 2
    assert "no such file" in capsys.readouterr().err

    assert main([str(tmp_path)]) == 2
    assert "not a file" in capsys.readouterr().err

    empty = _write(tmp_path, "empty.log", "START RequestId: abc Version: $LATEST\n")
    assert main([str(empty)]) == 2
    assert "no REPORT lines" in capsys.readouterr().err

    binary = tmp_path / "binary.log"
    binary.write_bytes(b"\xff\xfe not utf-8")
    assert main([str(binary)]) == 2

    assert main(["--arch", "sparc"]) == 2
    assert main(["--pricing", str(tmp_path / "no-prices.json")]) == 2

    bad_arch = _write(tmp_path, "bad-arch.log", "# architecture: sparc\n" + report_line())
    assert main([str(bad_arch)]) == 2


def test_custom_pricing_and_legacy_init_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prices = tmp_path / "prices.json"
    prices.write_text(
        json.dumps(
            {
                "example": False,
                "region": "eu-west-1",
                "description": "flat test rate",
                "request_usd_per_million": 0.20,
                "gb_second_usd": {"x86_64": 0, "arm64": 0},
            }
        ),
        encoding="utf-8",
    )
    path = _write(
        tmp_path,
        "fn.log",
        report_line(duration=10, billed=100, memory=128, used=64, init=500),
    )
    assert main([str(path), "--pricing", str(prices), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["prices_are_examples"] is False
    assert payload["functions"][0]["cost_per_million_usd"] == pytest.approx(0.20)
    assert payload["functions"][0]["billed_duration_mean_ms"] == pytest.approx(100)

    assert main([str(path), "--pricing", str(prices), "--add-init-duration", "--json"]) == 0
    legacy = json.loads(capsys.readouterr().out)
    assert legacy["functions"][0]["billed_duration_mean_ms"] == pytest.approx(600)
    assert "before 2025-08-01" in legacy["assumptions"]["init_duration"]


def test_module_entrypoint() -> None:
    env = dict(**__import__("os").environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    completed = subprocess.run(
        [sys.executable, "-m", "lambdatune", "--help"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert completed.returncode == 0
    assert "--fail-on" in completed.stdout
    assert "--json" in completed.stdout


def test_example_logs_match_the_demo(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(EXAMPLES + ["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    by_function = {row["function"]: row for row in payload["functions"]}
    assert list(by_function) == [
        "billing-worker",
        "healthcheck",
        "orders-api",
        "thumbnail",
    ]

    billing = by_function["billing-worker"]
    assert billing["memory_size_mb"] == 256
    assert billing["invocations"] == 12
    assert billing["cold_starts"] == 3
    assert billing["peak_memory_used_mb"] == 240
    assert billing["status"] == "under"
    assert billing["suggested_memory_mb"] == 300
    assert billing["cost_delta_per_million_usd"] > 0

    health = by_function["healthcheck"]
    assert health["memory_size_mb"] == 128
    assert health["invocations"] == 8
    assert health["cold_starts"] == 1
    assert health["peak_memory_used_mb"] == 40
    assert health["status"] == "over"
    assert health["suggested_memory_mb"] == 128
    assert health["suggestion_clamped"] is True
    assert health["cost_delta_per_million_usd"] == pytest.approx(0)

    orders = by_function["orders-api"]
    assert orders["architecture"] == "x86_64"
    assert orders["memory_size_mb"] == 1024
    assert orders["invocations"] == 12
    assert orders["cold_starts"] == 2
    assert orders["peak_memory_used_mb"] == 180
    assert orders["status"] == "over"
    assert orders["suggested_memory_mb"] == 225
    assert orders["cost_delta_per_million_usd"] < 0

    thumb = by_function["thumbnail"]
    assert thumb["architecture"] == "arm64"
    assert thumb["memory_size_mb"] == 512
    assert thumb["invocations"] == 12
    assert thumb["cold_starts"] == 1
    assert thumb["peak_memory_used_mb"] == 400
    assert thumb["status"] == "ok"
    assert thumb["suggested_memory_mb"] == 500
    assert thumb["cost_delta_per_million_usd"] < 0

    assert payload["summary"] == {
        "groups": 4,
        "over_provisioned": 2,
        "under_provisioned": 1,
        "ok": 1,
    }
    assert payload["prices_are_examples"] is True

    assert main(EXAMPLES) == 0
    table = capsys.readouterr().out
    assert "EXAMPLE" in table
    assert "128*" in table
    assert "billing-worker" in table

    assert main(EXAMPLES + ["--fail-on", "any"]) == 1
