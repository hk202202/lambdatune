"""Parse Lambda REPORT lines from text, stdin, or CloudWatch Logs JSON."""

from __future__ import annotations

import json
import re
from typing import Iterator

from lambdatune.models import Invocation

MIN_MEMORY_MB = 128
MAX_MEMORY_MB = 10240

_REQUEST_ID = re.compile(r"REPORT\s+RequestId:\s*(\S+)", re.IGNORECASE)
_BILLED = re.compile(r"Billed\s+Duration:\s*([\d.]+)\s*ms", re.IGNORECASE)
_MEMORY = re.compile(r"Memory\s+Size:\s*([\d.]+)\s*MB", re.IGNORECASE)
_MAX_MEMORY = re.compile(r"Max\s+Memory\s+Used:\s*([\d.]+)\s*MB", re.IGNORECASE)
_INIT = re.compile(r"Init\s+Duration:\s*([\d.]+)\s*ms", re.IGNORECASE)
_DURATION = re.compile(r"Duration:\s*([\d.]+)\s*ms", re.IGNORECASE)
_DURATION_PREFIX = ("billed", "init", "restore")

_FUNCTION_LINE = re.compile(
    r"^\s*(?:#\s*)?(?:function|log[-_ ]?group)\s*[:=]\s*(\S+)\s*$",
    re.IGNORECASE,
)
_ARCH_LINE = re.compile(
    r"^\s*(?:#\s*)?(?:arch(?:itecture)?)\s*[:=]\s*(\S+)\s*$",
    re.IGNORECASE,
)
_META_LINE = re.compile(r"^\s*#\s*lambdatune\b(.*)$", re.IGNORECASE)
_META_FUNCTION = re.compile(r"\b(?:function|log[-_ ]?group)\s*[:=]\s*(\S+)", re.IGNORECASE)
_META_ARCH = re.compile(r"\barch(?:itecture)?\s*[:=]\s*(\S+)", re.IGNORECASE)

_ACCOUNT_LOG = re.compile(r"^\d{12}:(.+)$")
_LAMBDA_ARN = re.compile(
    r"^arn:aws[a-z0-9-]*:lambda:[^:]+:\d{12}:function:([^:\s]+)(?::\S+)?$",
    re.IGNORECASE,
)
_LAMBDA_GROUP = "/aws/lambda/"


class InputError(ValueError):
    """The log input could not be read or decoded."""


def normalize_architecture(value: str) -> str:
    key = value.strip().lower().replace("-", "_")
    if key in {"x86", "x86_64", "amd64"}:
        return "x86_64"
    if key in {"arm", "arm64", "aarch64", "graviton"}:
        return "arm64"
    raise InputError(
        f"unknown architecture {value!r} (expected x86_64, x86, or arm64)"
    )


def function_name(value: str) -> str:
    """Reduce a log group, Insights ``@log`` value, or Lambda ARN to a name."""

    text = value.strip().strip('"').strip("'")
    account = _ACCOUNT_LOG.match(text)
    if account:
        text = account.group(1).strip()
    arn = _LAMBDA_ARN.match(text)
    if arn:
        return arn.group(1)
    if text.startswith(_LAMBDA_GROUP):
        return text[len(_LAMBDA_GROUP) :]
    return text


def parse(
    text: str,
    *,
    function: str = "unknown",
    architecture: str = "x86_64",
) -> list[Invocation]:
    """Parse every REPORT record in a text blob or CloudWatch JSON document."""

    default_function = function_name(function) or "unknown"
    default_arch = normalize_architecture(architecture)
    stripped = text.lstrip("\ufeff")
    if not stripped.strip():
        return []
    if stripped.lstrip()[:1] in "{[":
        decoded = _parse_json_stream(stripped, default_function, default_arch)
        if decoded is not None:
            return decoded
    return list(_parse_text(stripped, default_function, default_arch))


def _parse_json_stream(
    text: str,
    function: str,
    architecture: str,
) -> list[Invocation] | None:
    """Parse a JSON document, JSONL, or concatenated JSON values.

    Returns None when the text is not JSON, so the caller can treat it as a
    plain log. A valid JSON value that contains no REPORT lines returns an
    empty list.
    """

    decoder = json.JSONDecoder()
    index = _skip_ws(text, 0)
    if index >= len(text) or text[index] not in "{[":
        return None
    found = False
    records: list[Invocation] = []
    while index < len(text):
        index = _skip_ws(text, index)
        if index >= len(text):
            break
        if text[index] not in "{[":
            if not found:
                return None
            records.extend(_parse_text(text[index:], function, architecture))
            break
        try:
            value, end = decoder.raw_decode(text, index)
        except json.JSONDecodeError:
            if not found:
                return None
            records.extend(_parse_text(text[index:], function, architecture))
            break
        found = True
        records.extend(_walk_json(value, function, architecture))
        index = end
    return records if found else None


def _skip_ws(text: str, index: int) -> int:
    length = len(text)
    while index < length and text[index].isspace():
        index += 1
    return index


def _walk_json(
    node: object,
    function: str,
    architecture: str,
) -> Iterator[Invocation]:
    if isinstance(node, list):
        for item in node:
            yield from _walk_json(item, function, architecture)
        return
    if not isinstance(node, dict):
        return

    function = _function_from_mapping(node, function)
    if _is_platform_report(node):
        invocation = _platform_invocation(node, function, architecture)
        if invocation is not None:
            yield invocation
        return

    results = node.get("results")
    if isinstance(results, list) and results and isinstance(results[0], list):
        for row in results:
            yield from _walk_query_row(row, function, architecture)
        return

    events = node.get("logEvents")
    if not isinstance(events, list):
        events = node.get("events")
    if isinstance(events, list):
        for event in events:
            yield from _walk_json(event, function, architecture)
        return

    message = _message_of(node)
    if message is not None:
        yield from _parse_message(message, function, architecture)


def _walk_query_row(
    row: object,
    function: str,
    architecture: str,
) -> Iterator[Invocation]:
    if not isinstance(row, list):
        return
    fields: dict[str, str] = {}
    for cell in row:
        if isinstance(cell, dict):
            key = cell.get("field")
            value = cell.get("value")
            if isinstance(key, str) and isinstance(value, str):
                fields[key] = value
    log_name = fields.get("@log") or fields.get("logGroup")
    if log_name:
        function = function_name(log_name) or function
    message = fields.get("@message") or fields.get("message")
    if message:
        yield from _parse_message(message, function, architecture)


def _function_from_mapping(node: dict[str, object], default: str) -> str:
    for key in ("logGroup", "@log", "log_group"):
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            return function_name(value) or default
    return default


def _message_of(node: dict[str, object]) -> str | None:
    for key in ("message", "@message", "msg"):
        value = node.get(key)
        if isinstance(value, str):
            return value
    return None


def _is_platform_report(node: dict[str, object]) -> bool:
    kind = node.get("type")
    if kind == "platform.report":
        return True
    record = node.get("record")
    if isinstance(record, dict) and isinstance(record.get("metrics"), dict):
        metrics = record["metrics"]
        return "memorySizeMB" in metrics and "billedDurationMs" in metrics
    metrics = node.get("metrics")
    return (
        isinstance(metrics, dict)
        and "memorySizeMB" in metrics
        and "billedDurationMs" in metrics
    )


def _platform_invocation(
    node: dict[str, object],
    function: str,
    architecture: str,
) -> Invocation | None:
    record = node.get("record")
    if not isinstance(record, dict):
        record = node
    metrics = record.get("metrics")
    if not isinstance(metrics, dict):
        return None
    request_id = record.get("requestId") or node.get("requestId") or ""
    if not isinstance(request_id, str):
        request_id = str(request_id)
    try:
        duration = float(metrics["durationMs"])
        billed = float(metrics["billedDurationMs"])
        memory = int(float(metrics["memorySizeMB"]))
        used = int(float(metrics["maxMemoryUsedMB"]))
    except (KeyError, TypeError, ValueError):
        return None
    if memory <= 0 or used < 0 or duration < 0 or billed < 0:
        return None
    init = metrics.get("initDurationMs")
    init_ms: float | None
    if init is None:
        init_ms = None
    else:
        try:
            init_ms = float(init)
        except (TypeError, ValueError):
            return None
    return Invocation(
        function=function or "unknown",
        architecture=architecture,
        request_id=request_id,
        duration_ms=duration,
        billed_duration_ms=billed,
        memory_size_mb=memory,
        max_memory_used_mb=used,
        init_duration_ms=init_ms,
    )


def _parse_message(
    message: str,
    function: str,
    architecture: str,
) -> Iterator[Invocation]:
    stripped = message.strip()
    if stripped.startswith("{") and (
        "platform.report" in stripped or "memorySizeMB" in stripped
    ):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict) and _is_platform_report(data):
            invocation = _platform_invocation(data, function, architecture)
            if invocation is not None:
                yield invocation
                return
    yield from _parse_text(message, function, architecture)


def _parse_text(
    text: str,
    function: str,
    architecture: str,
) -> Iterator[Invocation]:
    pending: list[str] = []

    def flush() -> Iterator[Invocation]:
        nonlocal pending
        if not pending:
            return
        block = "".join(pending)
        pending = []
        invocation = _invocation_from_report(block, function, architecture)
        if invocation is not None:
            yield invocation

    for raw_line in text.splitlines(keepends=True):
        line = raw_line.strip()
        meta = _META_LINE.match(line)
        if meta:
            yield from flush()
            function, architecture = _apply_meta(meta.group(1), function, architecture)
            continue
        named = _FUNCTION_LINE.match(line)
        if named:
            yield from flush()
            function = function_name(named.group(1)) or function
            continue
        arch = _ARCH_LINE.match(line)
        if arch:
            yield from flush()
            architecture = normalize_architecture(arch.group(1))
            continue
        if _REQUEST_ID.search(line):
            yield from flush()
            pending = [_with_newline(raw_line)]
            continue
        if pending:
            # Keep reading a REPORT that wrapped before Init Duration. Stop at
            # the next log record or any line that is not a duration/memory field.
            if _continues_report(line) and not _starts_new_record(line):
                pending.append(_with_newline(raw_line))
                continue
            yield from flush()
    yield from flush()


def _with_newline(raw_line: str) -> str:
    return raw_line if raw_line.endswith("\n") else raw_line + "\n"


def _apply_meta(body: str, function: str, architecture: str) -> tuple[str, str]:
    named = _META_FUNCTION.search(body)
    if named:
        function = function_name(named.group(1)) or function
    arch = _META_ARCH.search(body)
    if arch:
        architecture = normalize_architecture(arch.group(1))
    return function, architecture


def _starts_new_record(line: str) -> bool:
    head = line.lstrip()
    return head.startswith(("START ", "END ", "REPORT "))


def _continues_report(line: str) -> bool:
    if not line:
        return False
    lowered = line.lower()
    return (
        "duration:" in lowered
        or "memory size:" in lowered
        or "max memory used:" in lowered
    )


def _handler_duration(text: str) -> float | None:
    for match in _DURATION.finditer(text):
        prefix = text[max(0, match.start() - 16) : match.start()]
        word = prefix.lower().rstrip().split()[-1] if prefix.strip() else ""
        # The character immediately before "Duration" decides which field it is.
        tail = prefix.rstrip().lower()
        if any(tail.endswith(label) for label in _DURATION_PREFIX):
            continue
        if word in _DURATION_PREFIX:
            continue
        return float(match.group(1))
    return None


def _invocation_from_report(
    text: str,
    function: str,
    architecture: str,
) -> Invocation | None:
    request = _REQUEST_ID.search(text)
    billed = _BILLED.search(text)
    memory = _MEMORY.search(text)
    used = _MAX_MEMORY.search(text)
    duration = _handler_duration(text)
    if not request or not billed or not memory or not used or duration is None:
        return None
    if duration < 0:
        return None
    try:
        billed_ms = float(billed.group(1))
        memory_mb = int(float(memory.group(1)))
        used_mb = int(float(used.group(1)))
    except ValueError:
        return None
    if billed_ms < 0 or memory_mb <= 0 or used_mb < 0:
        return None
    init_match = _INIT.search(text)
    init_ms = float(init_match.group(1)) if init_match else None
    if init_ms is not None and init_ms < 0:
        return None
    return Invocation(
        function=function or "unknown",
        architecture=architecture,
        request_id=request.group(1),
        duration_ms=duration,
        billed_duration_ms=billed_ms,
        memory_size_mb=memory_mb,
        max_memory_used_mb=used_mb,
        init_duration_ms=init_ms,
    )
