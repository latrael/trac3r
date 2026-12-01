"""Robust, bounded-window checks for one time-ordered sensor stream."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from itertools import combinations
from math import sqrt, ulp
from statistics import median, quantiles
from typing import Literal

MAD_TO_SIGMA = 1.4826
MIN_CADENCE_INTERVALS = 4
LEVEL_WINDOW = 5
POINT_WINDOW = 11
MIN_POINT_SEGMENT = 6
MIN_NOISE_SEGMENT = 12


@dataclass(frozen=True, slots=True)
class Observation:
    row: int
    time: datetime
    value: float


@dataclass(frozen=True, slots=True)
class Finding:
    kind: str
    rows: tuple[int, ...]
    severity: Literal["medium", "high"]
    message: str
    observed: str | None = None
    expected: str | None = None


def sampling_gaps(points: list[Observation]) -> list[tuple[int, Finding]]:
    intervals = [
        (right.time - left.time).total_seconds() for left, right in zip(points, points[1:])
    ]
    if len(intervals) < MIN_CADENCE_INTERVALS:
        return []

    cadence = median(intervals)
    threshold = max(1.75 * cadence, cadence + 4 * _mad_scale(intervals, cadence))
    findings = []
    for i, interval in enumerate(intervals, start=1):
        if interval > threshold:
            left, right = points[i - 1], points[i]
            findings.append((i, Finding(
                "sampling_gap", (left.row, right.row), "medium",
                f"Sampling gap between rows {left.row} and {right.row}: "
                f"{interval:.6g}s between readings, typical interval {cadence:.6g}s",
                observed=f"{interval:.6g}", expected=f"{cadence:.6g}",
            )))
    return findings


def level_shifts(points: list[Observation]) -> list[tuple[int, Finding]]:
    noise = _noise_floor(points)
    candidates = []
    for i in range(LEVEL_WINDOW, len(points) - LEVEL_WINDOW + 1):
        before = points[i - LEVEL_WINDOW:i]
        after = points[i:i + LEVEL_WINDOW]
        origin = after[0].time
        x_before = _coordinates(before, origin)
        x_after = _coordinates(after, origin)
        # Fit a common trend from pairs within each side. Pairs that cross
        # the candidate boundary would absorb the step into the trend.
        slope = median(_pairwise_slopes(x_before) + _pairwise_slopes(x_after))
        detrended_before = [value - slope * t for t, value in x_before]
        detrended_after = [value - slope * t for t, value in x_after]
        left, right = median(detrended_before), median(detrended_after)
        delta = right - left
        jump = detrended_after[0] - detrended_before[-1]
        residuals = [value - left for value in detrended_before] + [
            value - right for value in detrended_after
        ]
        typical_level = median(abs(point.value) for point in before + after)
        limit = max(
            6 * max(_robust_scale(residuals), noise), 0.02 * typical_level, 8 * ulp(typical_level)
        )
        if abs(delta) <= limit or jump * delta <= 0 or abs(jump) < max(0.5 * abs(delta), 4 * noise):
            continue
        midpoint = (left + right) / 2
        if (
            sum((value - midpoint) * delta < 0 for value in detrended_before) < LEVEL_WINDOW - 1
            or sum((value - midpoint) * delta > 0 for value in detrended_after) < LEVEL_WINDOW - 1
        ):
            continue
        direction = "up" if delta > 0 else "down"
        candidates.append((abs(delta) / limit, i, Finding(
            "level_shift", tuple(point.row for point in after), "high",
            f"Level shift {direction} at row {after[0].row}: "
            f"estimated baseline moved from {left:.6g} to {right:.6g}",
            observed=f"{right:.6g}", expected=f"{left:.6g}",
        )))

    # Neighboring splits around the same transition share evidence. Keep
    # the strongest split, breaking ties by the earliest time.
    selected: list[tuple[int, Finding]] = []
    for _, i, finding in sorted(candidates, key=lambda entry: (-entry[0], entry[1])):
        if all(abs(i - split) >= LEVEL_WINDOW for split, _ in selected):
            selected.append((i, finding))
    return sorted(selected, key=lambda entry: entry[0])


def point_outliers(points: list[Observation]) -> list[Finding]:
    if len(points) < MIN_POINT_SEGMENT:
        return []

    findings = []
    noise = _noise_floor(points)
    width = min(len(points), POINT_WINDOW)
    for i, point in enumerate(points):
        start = max(0, min(i - width // 2, len(points) - width))
        neighbors = points[start:i] + points[i + 1:start + width]
        coordinates = _coordinates(neighbors, point.time)
        slope = median(_pairwise_slopes(coordinates))
        detrended = [value - slope * t for t, value in coordinates]
        expected = median(detrended)
        typical_level = median(abs(neighbor.value) for neighbor in neighbors)
        # One-sided prediction at a series edge is less reliable.
        threshold = 5 if start < i < start + width - 1 else 7
        limit = max(
            threshold * max(_robust_scale(detrended, expected), noise),
            0.005 * typical_level,
            8 * ulp(max(typical_level, abs(expected))),
        )
        error = point.value - expected
        if abs(error) <= limit:
            continue
        if 0 < i < len(points) - 1:
            # A smooth curved trend can depart from the fitted line without
            # an abrupt change at this reading.
            local_error = _interpolation_error(points[i - 1], point, points[i + 1])
            if local_error * error <= 0 or abs(local_error) < max(2.5 * noise, 0.25 * abs(error)):
                continue
        direction = "above" if error > 0 else "below"
        findings.append(Finding(
            "point_outlier", (point.row,), "high" if abs(error) > 2 * limit else "medium",
            f"Point outlier at row {point.row}: {point.value:.6g} is "
            f"{direction} the local trend estimate {expected:.6g}",
            observed=f"{point.value:.6g}", expected=f"{expected:.6g}",
        ))
    return findings


def _coordinates(points: list[Observation], origin: datetime) -> list[tuple[float, float]]:
    return [((point.time - origin).total_seconds(), point.value) for point in points]


def _pairwise_slopes(points: list[tuple[float, float]]) -> list[float]:
    return [(v2 - v1) / (t2 - t1) for (t1, v1), (t2, v2) in combinations(points, 2)]


def _mad_scale(values: list[float], center: float) -> float:
    return MAD_TO_SIGMA * median(abs(value - center) for value in values)


def _robust_scale(values: list[float], center: float | None = None) -> float:
    mad = _mad_scale(values, median(values) if center is None else center)
    # Quantized sensors can have a tied median with a nonzero central spread.
    q1, _, q3 = quantiles(values, n=4, method="inclusive")
    return max(mad, (q3 - q1) / 1.349)


def _noise_floor(points: list[Observation]) -> float:
    if len(points) < MIN_NOISE_SEGMENT:
        return 0.0

    # A straight trend cancels in these residuals. The normalization makes
    # each residual comparable to one reading under independent equal noise.
    residuals = [
        _interpolation_error(left, middle, right)
        for left, middle, right in zip(points, points[1:], points[2:])
    ]
    return _robust_scale(residuals)


def _interpolation_error(left: Observation, middle: Observation, right: Observation) -> float:
    weight = (middle.time - left.time) / (right.time - left.time)
    estimate = (1 - weight) * left.value + weight * right.value
    return (middle.value - estimate) / sqrt(1 + weight**2 + (1 - weight)**2)
