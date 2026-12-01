from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


VerifyStatus = Literal["verified", "flagged"]


class AnomalyFinding(BaseModel):
    kind: Literal[
        "invalid_observation", "duplicate_reading", "timestamp_conflict",
        "sampling_gap", "point_outlier", "level_shift",
    ]
    severity: Literal["medium", "high"]
    source: str | None
    rows: list[int]
    affectedRows: int
    observed: str | None
    expected: str | None


class AnalysisCoverage(BaseModel):
    rows: int
    sources: int
    cadenceEvaluatedSources: int
    levelShiftEvaluatedSources: int
    pointScoredRows: int


class VerifyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: VerifyStatus
    trustScore: float = Field(..., ge=0.0, le=1.0)
    flags: list[str]
    detectorVersion: str
    findingCount: int
    findings: list[AnomalyFinding]
    coverage: AnalysisCoverage
    hash: str
    algorithm: str
    timestamp: datetime
