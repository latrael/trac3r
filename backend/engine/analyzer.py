"""Deterministic anomaly reports for timestamped numeric readings."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from datetime import datetime, timezone
from math import isfinite, sqrt

from . import DETECTOR_VERSION
from .timeseries import (
    LEVEL_WINDOW,
    MIN_CADENCE_INTERVALS,
    MIN_POINT_SEGMENT,
    Finding,
    Observation,
    level_shifts,
    point_outliers,
    sampling_gaps,
)

MAX_FINDINGS = 20
MAX_ROWS_PER_FINDING = 8


def analyze(dataset: list[dict]) -> dict:
    streams, invalid = _group_observations(dataset)
    findings = [
        (source, Finding(
            "invalid_observation", tuple(rows), "high",
            f"Invalid observation: {len(rows)} row(s) lack a usable source, timestamp, or value",
        ))
        for source, rows in invalid.items()
    ]
    coverage = {
        "rows": len(dataset),
        "sources": len(streams),
        "cadenceEvaluatedSources": 0,
        "levelShiftEvaluatedSources": 0,
        "pointScoredRows": 0,
    }

    for source, observations in streams.items():
        points, conflicts, duplicates = _resolve_timestamps(observations)
        gaps = sampling_gaps(points)
        source_findings = duplicates + [finding for _, finding in gaps]
        coverage["cadenceEvaluatedSources"] += len(points) > MIN_CADENCE_INTERVALS
        source_compared_levels = False
        for interval in _segments(points, [split for split, _ in gaps]):
            block = [point for point in interval if point.row not in conflicts]
            shifts = level_shifts(block)
            source_compared_levels |= len(block) >= 2 * LEVEL_WINDOW
            source_findings.extend(finding for _, finding in shifts)
            for regime in _segments(block, [split for split, _ in shifts]):
                if len(regime) >= MIN_POINT_SEGMENT:
                    coverage["pointScoredRows"] += len(regime)
                    source_findings.extend(point_outliers(regime))
        coverage["levelShiftEvaluatedSources"] += source_compared_levels
        findings.extend((source, finding) for finding in source_findings)

    findings.sort(key=lambda entry: (entry[1].severity != "high", entry[1].rows[0], entry[1].kind))
    affected_rows = {row for _, finding in findings for row in finding.rows}
    penalty = 0.4 if any(finding.severity == "high" for _, finding in findings) else 0.2
    score = 1.0
    if findings:
        prevalence = len(affected_rows) / len(dataset)
        score = round(max(0, 1 - penalty - 0.6 * sqrt(prevalence)), 2)
    displayed = findings[:MAX_FINDINGS]
    return {
        "detectorVersion": DETECTOR_VERSION,
        "trustScore": score,
        "status": "flagged" if findings else "verified",
        "flags": [
            f"{source!r}: {finding.message}" if source is not None else finding.message
            for source, finding in displayed
        ],
        "findingCount": len(findings),
        "findings": [
            {
                "kind": finding.kind,
                "severity": finding.severity,
                "source": source,
                "rows": list(finding.rows[:MAX_ROWS_PER_FINDING]),
                "affectedRows": len(finding.rows),
                "observed": finding.observed,
                "expected": finding.expected,
            }
            for source, finding in displayed
        ],
        "coverage": coverage,
    }


def _group_observations(
    dataset: list[dict],
) -> tuple[dict[str, list[Observation]], dict[str | None, list[int]]]:
    streams = defaultdict(list)
    invalid = defaultdict(list)
    for row_number, row in enumerate(dataset, start=1):
        source = row.get("source")
        if not isinstance(source, str) or not source.strip():
            invalid[None].append(row_number)
            continue
        try:
            time = datetime.fromisoformat(str(row.get("timestamp")).replace("Z", "+00:00"))
            if time.tzinfo is None:
                time = time.replace(tzinfo=timezone.utc)
            else:
                time = time.astimezone(timezone.utc)
            value = float(row.get("value"))
            if not isfinite(value) or abs(value) >= 1e126:
                raise ValueError("Reading outside the supported numeric range")
        except (TypeError, ValueError, OverflowError):
            invalid[source].append(row_number)
            continue
        streams[source].append(Observation(row_number, time, value))
    return streams, invalid


def _resolve_timestamps(
    observations: list[Observation],
) -> tuple[list[Observation], set[int], list[Finding]]:
    by_time = defaultdict(list)
    for point in observations:
        by_time[point.time].append(point)

    points = []
    conflicts = set()
    findings = []
    for time, readings in sorted(by_time.items()):
        first = readings[0]
        points.append(first)
        if len(readings) == 1:
            continue
        rows = tuple(point.row for point in readings)
        if any(point.value != first.value for point in readings):
            conflicts.add(first.row)
            findings.append(Finding(
                "timestamp_conflict", rows, "high",
                f"Conflicting readings at {time.isoformat()} starting at row {first.row}",
            ))
        else:
            findings.append(Finding(
                "duplicate_reading", rows, "medium",
                f"{len(rows)} identical readings at {time.isoformat()} starting at row {first.row}",
            ))
    return points, conflicts, findings


def _segments(points: list[Observation], splits: list[int]) -> Iterator[list[Observation]]:
    for start, end in zip([0, *splits], [*splits, len(points)]):
        yield points[start:end]
