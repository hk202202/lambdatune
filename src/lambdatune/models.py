"""Shared records for parsed invocations and per-group summaries."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Invocation:
    """One Lambda REPORT line (one billed invocation record)."""

    function: str
    architecture: str
    request_id: str
    duration_ms: float
    billed_duration_ms: float
    memory_size_mb: int
    max_memory_used_mb: int
    init_duration_ms: float | None

    @property
    def cold_start(self) -> bool:
        return self.init_duration_ms is not None


@dataclass(frozen=True)
class MemoryGroup:
    """Aggregates for one function at one architecture and memory size."""

    function: str
    architecture: str
    memory_size_mb: int
    invocations: int
    cold_starts: int
    cold_start_rate: float
    duration_p50_ms: float
    duration_p95_ms: float
    duration_p99_ms: float
    billed_duration_mean_ms: float
    peak_memory_used_mb: int
    headroom: float
    status: str
    suggested_memory_mb: int
    suggestion_clamped: bool
    cost_per_million_usd: float
    suggested_cost_per_million_usd: float
    cost_delta_per_million_usd: float

    def to_dict(self) -> dict[str, object]:
        return {
            "function": self.function,
            "architecture": self.architecture,
            "memory_size_mb": self.memory_size_mb,
            "invocations": self.invocations,
            "cold_starts": self.cold_starts,
            "cold_start_rate": self.cold_start_rate,
            "duration_ms": {
                "p50": self.duration_p50_ms,
                "p95": self.duration_p95_ms,
                "p99": self.duration_p99_ms,
            },
            "billed_duration_mean_ms": self.billed_duration_mean_ms,
            "peak_memory_used_mb": self.peak_memory_used_mb,
            "headroom": self.headroom,
            "status": self.status,
            "suggested_memory_mb": self.suggested_memory_mb,
            "suggestion_clamped": self.suggestion_clamped,
            "cost_per_million_usd": self.cost_per_million_usd,
            "suggested_cost_per_million_usd": self.suggested_cost_per_million_usd,
            "cost_delta_per_million_usd": self.cost_delta_per_million_usd,
        }
