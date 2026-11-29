"""Shared REPORT-line builders."""

from __future__ import annotations

import math


def report_line(
    *,
    request_id: str = "req-1",
    duration: float = 10.0,
    billed: float | None = None,
    memory: int = 128,
    used: int = 64,
    init: float | None = None,
) -> str:
    if billed is None:
        billed = float(math.ceil(duration + (init or 0.0)))
    line = (
        f"REPORT RequestId: {request_id}\t"
        f"Duration: {duration} ms\t"
        f"Billed Duration: {billed} ms\t"
        f"Memory Size: {memory} MB\t"
        f"Max Memory Used: {used} MB"
    )
    if init is not None:
        line += f"\tInit Duration: {init} ms"
    return line
