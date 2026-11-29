"""Parser coverage for text REPORT lines and CloudWatch JSON."""

from __future__ import annotations

import json

import pytest

from lambdatune.parse import InputError, function_name, parse
from tests.conftest import report_line


def test_basic_report_line() -> None:
    found = parse(report_line(duration=15.5, billed=16, memory=256, used=80))
    assert len(found) == 1
    row = found[0]
    assert row.request_id == "req-1"
    assert row.duration_ms == 15.5
    assert row.billed_duration_ms == 16
    assert row.memory_size_mb == 256
    assert row.max_memory_used_mb == 80
    assert row.init_duration_ms is None
    assert row.cold_start is False
    assert row.function == "unknown"
    assert row.architecture == "x86_64"


def test_tabs_init_duration_and_xray_suffix() -> None:
    text = (
        "REPORT RequestId: 6234bffe-149a-b642-81ff-2e8e376d8aff\t"
        "Duration: 46.84 ms\tBilled Duration: 47 ms \tMemory Size: 192 MB\t"
        "Max Memory Used: 72 MB\t\n"
        "XRAY TraceId: 1-5e34a614-10bdxmplf1fb44f07bc535a1\t"
        "SegmentId: 07f5xmpl2d1f6f85\tSampled: true\n"
    )
    found = parse(text)
    assert len(found) == 1
    assert found[0].request_id.startswith("6234bffe-")
    assert found[0].duration_ms == pytest.approx(46.84)
    assert found[0].billed_duration_ms == 47
    assert found[0].memory_size_mb == 192
    assert found[0].max_memory_used_mb == 72
    assert found[0].cold_start is False

    documented = (
        "REPORT RequestId: 8f507cfc-xmpl-4697-b07a-ac58fc914c95  "
        "Duration: 15.74 ms  Billed Duration: 147 ms Memory Size: 128 MB "
        "Max Memory Used: 56 MB  Init Duration: 130.49 ms\n"
    )
    cold = parse(documented)[0]
    assert cold.duration_ms == pytest.approx(15.74)
    assert cold.billed_duration_ms == 147
    assert cold.max_memory_used_mb == 56
    assert cold.init_duration_ms == pytest.approx(130.49)
    assert cold.cold_start is True


def test_wrapped_report_includes_init_duration() -> None:
    text = (
        "REPORT RequestId: xxxxx   Duration: 250.06 ms  "
        "Billed Duration: 351 ms  Memory Size: 1024 MB\n"
        "Max Memory Used: 350 MB   Init Duration: 100.77 ms \n"
    )
    found = parse(text)
    assert len(found) == 1
    row = found[0]
    assert row.duration_ms == pytest.approx(250.06)
    assert row.billed_duration_ms == 351
    assert row.memory_size_mb == 1024
    assert row.max_memory_used_mb == 350
    assert row.init_duration_ms == pytest.approx(100.77)


def test_ignores_start_end_application_and_incomplete_lines() -> None:
    text = "\n".join(
        [
            "START RequestId: req-1 Version: $LATEST",
            "2026-01-15T00:00:00.000Z req-1 INFO Duration: not a report",
            "END RequestId: req-1",
            "REPORT RequestId: broken Duration: 1 ms",
            report_line(request_id="req-9", duration=4, memory=128, used=20),
        ]
    )
    found = parse(text)
    assert [row.request_id for row in found] == ["req-9"]


def test_directives_log_group_arn_and_meta_line() -> None:
    assert function_name("123456789012:/aws/lambda/orders-api") == "orders-api"
    assert function_name("/aws/lambda/orders-api") == "orders-api"
    assert (
        function_name(
            "arn:aws:lambda:us-east-1:123456789012:function:orders-api:PROD"
        )
        == "orders-api"
    )
    text = "\n".join(
        [
            "# log group: /aws/lambda/orders-api",
            "# architecture: arm64",
            report_line(request_id="a"),
            "# lambdatune function=thumbnail arch=x86_64",
            report_line(request_id="b"),
            "function: arn:aws:lambda:us-east-1:123456789012:function:from-arn",
            report_line(request_id="c"),
        ]
    )
    found = parse(text, function="fallback", architecture="x86_64")
    assert [(row.request_id, row.function, row.architecture) for row in found] == [
        ("a", "orders-api", "arm64"),
        ("b", "thumbnail", "x86_64"),
        ("c", "from-arn", "x86_64"),
    ]
    with pytest.raises(InputError):
        parse("# architecture: sparc\n" + report_line())


def test_cloudwatch_subscription_and_filter_export() -> None:
    subscription = {
        "messageType": "DATA_MESSAGE",
        "owner": "123456789012",
        "logGroup": "/aws/lambda/billing-worker",
        "logStream": "2026/01/15/[$LATEST]abc",
        "logEvents": [
            {"id": "1", "timestamp": 1, "message": "START RequestId: s Version: $LATEST\n"},
            {"id": "2", "timestamp": 2, "message": report_line(request_id="s", memory=256, used=200)},
        ],
    }
    found = parse(json.dumps(subscription))
    assert len(found) == 1
    assert found[0].function == "billing-worker"
    assert found[0].memory_size_mb == 256

    filtered = {
        "events": [
            {
                "logStreamName": "2026/01/15/[$LATEST]abc",
                "timestamp": 1,
                "message": report_line(request_id="f", memory=512, used=100),
                "eventId": "1",
            }
        ],
        "searchedLogStreams": [],
    }
    named = parse(json.dumps(filtered), function="from-flag")
    assert named[0].function == "from-flag"
    assert named[0].request_id == "f"

    control = {"messageType": "CONTROL_MESSAGE", "logEvents": []}
    assert parse(json.dumps(control)) == []


def test_insights_export_and_query_results() -> None:
    insights = [
        {
            "@timestamp": "2026-01-15 00:00:00.000",
            "@message": report_line(request_id="i", memory=128, used=40),
            "@logStream": "2026/01/15/[$LATEST]abc",
            "@log": "123456789012:/aws/lambda/healthcheck",
        }
    ]
    found = parse(json.dumps(insights))
    assert found[0].function == "healthcheck"
    assert found[0].max_memory_used_mb == 40

    query = {
        "results": [
            [
                {"field": "@log", "value": "123456789012:/aws/lambda/orders-api"},
                {"field": "@message", "value": report_line(request_id="q", memory=1024, used=180)},
                {"field": "@ptr", "value": "ignored"},
            ]
        ]
    }
    found = parse(json.dumps(query))
    assert found[0].function == "orders-api"
    assert found[0].request_id == "q"


def test_jsonl_platform_report_and_embedded_message() -> None:
    platform = {
        "time": "2026-01-15T00:00:00.000Z",
        "type": "platform.report",
        "record": {
            "requestId": "plat-1",
            "status": "success",
            "metrics": {
                "durationMs": 15.74,
                "billedDurationMs": 147,
                "memorySizeMB": 128,
                "maxMemoryUsedMB": 56,
                "initDurationMs": 130.49,
            },
        },
    }
    warm = {
        "type": "platform.report",
        "record": {
            "requestId": "plat-2",
            "metrics": {
                "durationMs": 3,
                "billedDurationMs": 3,
                "memorySizeMB": 128,
                "maxMemoryUsedMB": 40,
            },
        },
    }
    broken = {"type": "platform.report", "record": {"requestId": "nope", "metrics": {}}}
    lines = [
        json.dumps({"logGroup": "/aws/lambda/healthcheck", **platform}),
        json.dumps({"logGroup": "/aws/lambda/healthcheck", **warm}),
        json.dumps(broken),
    ]
    found = parse("\n".join(lines))
    assert [(row.request_id, row.cold_start, row.function) for row in found] == [
        ("plat-1", True, "healthcheck"),
        ("plat-2", False, "healthcheck"),
    ]

    wrapped = {
        "logGroup": "/aws/lambda/billing-worker",
        "logEvents": [{"message": json.dumps(platform)}],
    }
    embedded = parse(json.dumps(wrapped))
    assert embedded[0].function == "billing-worker"
    assert embedded[0].init_duration_ms == pytest.approx(130.49)
    assert embedded[0].billed_duration_ms == 147


def test_concatenated_json_and_text_that_only_looks_like_json() -> None:
    first = {
        "logGroup": "/aws/lambda/alpha",
        "logEvents": [{"message": report_line(request_id="a", memory=128, used=30)}],
    }
    second = {
        "logGroup": "/aws/lambda/beta",
        "logEvents": [{"message": report_line(request_id="b", memory=256, used=200)}],
    }
    blob = json.dumps(first) + "\n" + json.dumps(second)
    found = parse(blob)
    assert [(row.function, row.request_id) for row in found] == [
        ("alpha", "a"),
        ("beta", "b"),
    ]

    messy = "{not json\n" + report_line(request_id="text") + "\n"
    found = parse(messy)
    assert [row.request_id for row in found] == ["text"]


def test_restore_duration_tail_prefix_and_duplicate_ids() -> None:
    snapstart = (
        "REPORT RequestId: snap-1 Duration: 27.12 ms Billed Duration: 28 ms "
        "Memory Size: 128 MB Max Memory Used: 68 MB Restore Duration: 170.32 ms\n"
    )
    row = parse(snapstart)[0]
    assert row.duration_ms == pytest.approx(27.12)
    assert row.billed_duration_ms == 28
    assert row.init_duration_ms is None
    assert row.cold_start is False

    tailed = (
        "2026-01-15T12:00:01.123456+00:00 2026/01/15/[$LATEST]abc123 "
        + report_line(request_id="tail-1", memory=128, used=50)
        + "\n"
    )
    assert parse(tailed)[0].request_id == "tail-1"

    dupes = parse(report_line(request_id="same") + "\n" + report_line(request_id="same"))
    assert len(dupes) == 2


def test_empty_input_and_non_positive_memory_are_skipped() -> None:
    assert parse("") == []
    assert parse("   \n") == []
    assert parse(report_line(memory=0, used=0)) == []
    assert parse(report_line(used=-1)) == []
