"""LLM token usage models (ken #1261).

The contract every harness collector pushes to ``PUT /api/v1/tasks/<id>/usage``.
Counters are raw tokens in **disjoint** buckets: their sum is everything the model
consumed and produced. ``input_tokens`` excludes cached input (read or written);
``reasoning_tokens`` is a subset of ``output_tokens`` and ``cache_write_1h_tokens`` (the
cache written with a 1-hour TTL, billed higher) a subset of ``cache_write_tokens``. The
collector converts its provider's own semantics before pushing (doc/llm-usage.md); the
server only checks the contract and never applies prices.
"""

import json
from datetime import UTC, datetime
from typing import Annotated, Any, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

# Column widths of ``task_usage`` (migration 0024): a longer value must be a 422,
# not a pymysql DataError → 500.
HARNESS_MAX_LEN = 64
SESSION_MAX_LEN = 128
PROVIDER_MAX_LEN = 32
MODEL_MAX_LEN = 128
# task_usage.raw is TEXT: at most 65,535 *bytes* once serialised to JSON.
RAW_MAX_BYTES = 65_535
# BIGINT UNSIGNED / INT UNSIGNED upper bounds.
TOKENS_MAX = 2**64 - 1
CALLS_MAX = 2**32 - 1
# One push carries the rows of a single session: a handful of models at most.
ENTRIES_MAX = 100

# Identifiers are opaque to the server but must stay printable and free of HTML
# angle brackets (defence-in-depth, they are rendered on the card).
_IDENTIFIER = r"^[^<>\s][^<>]*$"

Tokens = Annotated[int, Field(ge=0, le=TOKENS_MAX)]


def _naive_utc(value: datetime | None) -> datetime | None:
    """Store timestamps as naive UTC, the convention of every DATETIME column."""
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


UtcDatetime = Annotated[datetime | None, AfterValidator(_naive_utc)]


class UsageEntry(BaseModel):
    """Cumulative token counters of one (harness, session, model) for a task."""

    model_config = ConfigDict(extra="forbid")

    harness: str = Field(
        ..., min_length=1, max_length=HARNESS_MAX_LEN, pattern=_IDENTIFIER
    )
    harness_version: str = Field("", max_length=HARNESS_MAX_LEN)
    session_id: str = Field(
        ..., min_length=1, max_length=SESSION_MAX_LEN, pattern=_IDENTIFIER
    )
    provider: str = Field("", max_length=PROVIDER_MAX_LEN)
    model: str = Field(..., min_length=1, max_length=MODEL_MAX_LEN, pattern=_IDENTIFIER)
    calls: int = Field(0, ge=0, le=CALLS_MAX)
    input_tokens: Tokens = 0
    output_tokens: Tokens = 0
    reasoning_tokens: Tokens = 0
    cache_read_tokens: Tokens = 0
    cache_write_tokens: Tokens = 0
    cache_write_1h_tokens: Tokens = 0
    started_at: UtcDatetime = None
    ended_at: UtcDatetime = None
    raw: dict[str, Any] | list[Any] | None = None

    @field_validator("harness_version", "provider")
    @classmethod
    def _no_angle_brackets(cls, value: str) -> str:
        """Reject HTML angle brackets in the free-form labels."""
        if "<" in value or ">" in value:
            msg = "angle brackets are not allowed"
            raise ValueError(msg)
        return value

    @field_validator("raw")
    @classmethod
    def _raw_fits_column(
        cls, value: dict[str, Any] | list[Any] | None
    ) -> dict[str, Any] | list[Any] | None:
        """Reject a ``raw`` payload that would overflow the TEXT column."""
        if value is not None and len(raw_json(value).encode("utf-8")) > RAW_MAX_BYTES:
            msg = f"raw exceeds {RAW_MAX_BYTES} bytes once serialised"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        """Enforce the disjoint-bucket contract and a sane time window."""
        if self.reasoning_tokens > self.output_tokens:
            msg = "reasoning_tokens is a subset of output_tokens"
            raise ValueError(msg)
        if self.cache_write_1h_tokens > self.cache_write_tokens:
            msg = "cache_write_1h_tokens is a subset of cache_write_tokens"
            raise ValueError(msg)
        if self.started_at and self.ended_at and self.ended_at < self.started_at:
            msg = "ended_at precedes started_at"
            raise ValueError(msg)
        return self

    def key(self) -> tuple[str, str, str]:
        """Return the (harness, session_id, model) identity of the row."""
        return (self.harness, self.session_id, self.model)


class UsagePush(BaseModel):
    """Body of ``PUT /api/v1/tasks/<id>/usage``: the rows of one or more sessions."""

    model_config = ConfigDict(extra="forbid")

    entries: list[UsageEntry] = Field(..., min_length=1, max_length=ENTRIES_MAX)

    @model_validator(mode="after")
    def _unique_keys(self) -> Self:
        """Refuse two entries for the same row: which one wins would be arbitrary."""
        keys = [e.key() for e in self.entries]
        if len(set(keys)) != len(keys):
            msg = "duplicate (harness, session_id, model) in entries"
            raise ValueError(msg)
        return self


class TaskUsage(BaseModel):
    """One stored usage row, as returned by ``GET /api/v1/tasks/<id>/usage``."""

    task_id: int
    harness: str
    harness_version: str
    session_id: str
    provider: str
    model: str
    calls: int
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cache_write_1h_tokens: int
    started_at: datetime | None
    ended_at: datetime | None
    reported_by: str
    updated_at: datetime


# Counters summed into the per-task totals of the GET response.
COUNTER_FIELDS: tuple[str, ...] = (
    "calls",
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "cache_write_1h_tokens",
)


def raw_json(value: dict[str, Any] | list[Any]) -> str:
    """Serialise ``raw`` the way it is stored (compact, key order kept)."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)
