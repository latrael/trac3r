from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, field_validator


class DatasetPoint(BaseModel):
    timestamp: datetime = Field(..., description="ISO-8601 timestamp (UTC recommended)")
    source: str = Field(..., max_length=128, description="Dataset source identifier (e.g., node name)")
    value: FiniteFloat = Field(
        ..., gt=-1e126, lt=1e126, description="Numeric value for the given timestamp/source"
    )

    @field_validator("value")
    @classmethod
    def validate_storage_range(cls, value: float) -> float:
        if 0 < abs(value) < 1e-130:
            raise ValueError("Nonzero values must have a magnitude of at least 1e-130")
        # DynamoDB can read an integral zero back without its original sign.
        return 0.0 if value == 0 else value

    @field_validator("timestamp")
    @classmethod
    def validate_utc_timestamp(cls, timestamp: datetime) -> datetime:
        if timestamp.tzinfo is not None:
            try:
                timestamp.astimezone(timezone.utc)
            except OverflowError as exc:
                raise ValueError("Timestamp must be representable in UTC") from exc
        return timestamp


class VerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset: list[DatasetPoint] = Field(..., min_length=1, max_length=500)
    algorithm: str | None = Field(
        None,
        max_length=128,
        description="Optional client label. detectorVersion identifies the engine actually used.",
    )
