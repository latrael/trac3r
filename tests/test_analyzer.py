from datetime import datetime, timedelta, timezone
from math import sin
from random import Random

import pytest

from backend.engine.analyzer import analyze
from demo.demo_data import clean_dataset, tampered_dataset

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def reading(seconds, value, source="sensor"):
    return {
        "timestamp": (START + timedelta(seconds=seconds)).isoformat(),
        "source": source,
        "value": value,
    }


def series(values, *, source="sensor", seconds=None):
    times = range(len(values)) if seconds is None else seconds
    return [reading(t, value, source) for t, value in zip(times, values)]


def of_kind(report, kind):
    return [finding for finding in report["findings"] if finding["kind"] == kind]


def test_real_sample_datasets_distinguish_clean_and_tampered():
    clean = analyze(clean_dataset)
    assert clean["status"] == "verified"
    assert clean["trustScore"] == 1
    assert clean["coverage"]["pointScoredRows"] == len(clean_dataset)
    assert clean["flags"] == []
    tampered = analyze(tampered_dataset)
    assert tampered["status"] == "flagged"
    assert tampered["trustScore"] < 0.60
    assert {"duplicate_reading", "sampling_gap", "point_outlier"} <= {
        finding["kind"] for finding in tampered["findings"]
    }


def test_interleaved_sources_keep_separate_baselines_and_cadences():
    slow = series([1000] * 12, source="slow", seconds=range(0, 24, 2))
    fast = series([-3] * 24, source="fast")
    readings = [point for pair in zip(slow, fast[:12]) for point in pair] + fast[12:]
    report = analyze(readings[::-1])
    assert report["status"] == "verified"
    assert report["coverage"] == {
        "rows": 36,
        "sources": 2,
        "cadenceEvaluatedSources": 2,
        "levelShiftEvaluatedSources": 2,
        "pointScoredRows": 36,
    }


def test_timezone_equivalent_duplicates_and_conflicts_are_classified_once():
    readings = series([10] * 13)
    readings += [
        {**readings[3], "timestamp": "2025-12-31T19:00:03-05:00"},
        {**readings[8], "value": 99},
        readings[8],
    ]
    report = analyze(readings)
    assert report["findingCount"] == 2
    [duplicate] = of_kind(report, "duplicate_reading")
    [conflict] = of_kind(report, "timestamp_conflict")
    assert duplicate["rows"] == [4, 14]
    assert conflict["rows"] == [9, 15, 16]
    # The conflict happened at a known time even though its value is unusable.
    assert not of_kind(report, "sampling_gap")
    assert report["coverage"]["pointScoredRows"] == 12


def test_sparse_and_invalid_observations_report_coverage():
    sparse = analyze(series([100, -100]))
    assert sparse["status"] == "verified"
    assert sparse["coverage"]["pointScoredRows"] == 0
    assert sparse["coverage"]["cadenceEvaluatedSources"] == 0
    invalid = analyze([reading(0, 1, "  "), reading(1, None), {}])
    assert invalid["status"] == "flagged"
    assert invalid["coverage"]["sources"] == 0
    assert sum(finding["affectedRows"] for finding in of_kind(invalid, "invalid_observation")) == 3


def test_sampling_gaps_ignore_timestamp_jitter_and_isolate_baselines():
    before = [0, 61, 119, 182, 243, 297]
    after = [540, 602, 658, 718, 781, 840]
    inputs = series([10] * len(before) + [100] * len(after), seconds=before + after)
    report = analyze(inputs)
    [gap] = of_kind(report, "sampling_gap")
    assert gap["rows"] == [6, 7]
    assert gap["observed"] == "243"
    assert 58 <= float(gap["expected"]) <= 62
    assert report["findingCount"] == 1


@pytest.mark.parametrize("anomaly", [-150, 400])
def test_local_trend_detects_spikes_and_drops_with_irregular_times(anomaly):
    times = [i * 3 + (i % 2) for i in range(25)]
    values = [-50 + 0.2 * seconds for seconds in times]
    expected = values[12]
    values[12] = anomaly
    report = analyze(series(values, seconds=times))
    [outlier] = of_kind(report, "point_outlier")
    assert outlier["rows"] == [13]
    assert float(outlier["expected"]) == pytest.approx(expected)
    assert outlier["severity"] == "high"
    assert report["findingCount"] == 1


def test_reports_multiple_outliers_and_handles_zero_mad():
    values = [0] * 40
    values[8] = 10
    values[29] = -10
    report = analyze(series(values))
    assert [f["rows"] for f in of_kind(report, "point_outlier")] == [[9], [30]]
    assert not of_kind(report, "level_shift")


@pytest.mark.parametrize("change", [-30, 30])
def test_detects_sustained_level_shift_without_burst_of_outliers(change):
    values = [100 + 0.25 * i + (change if i >= 15 else 0) for i in range(31)]
    report = analyze(series(values))
    [shift] = of_kind(report, "level_shift")
    assert shift["rows"][0] == 16
    assert float(shift["observed"]) - float(shift["expected"]) == pytest.approx(change)
    assert report["findingCount"] == 1


def test_noise_and_smooth_variation_are_not_automatically_anomalous():
    random = Random(42)
    readings = [
        *series([100 + 0.3 * i + random.gauss(0, 1) for i in range(70)], source="noisy trend"),
        *series([50 + 5 * sin(i / 4) for i in range(70)], source="smooth cycle"),
        *series([100, 100, 101, 100] * 10, source="quantized"),
    ]
    assert analyze(readings)["status"] == "verified"


def test_findings_are_bounded_and_score_accounts_for_undisplayed_evidence():
    data = [row for i in range(50) for row in (reading(i, 10), reading(i, 11))]
    report = analyze(data)
    assert report["findingCount"] == 50
    assert len(report["findings"]) == len(report["flags"]) == 20
    assert report["trustScore"] == 0
    repeated = analyze([reading(0, 10)] * 100)["findings"][0]
    assert len(repeated["rows"]) == 8
    assert repeated["affectedRows"] == 100


def test_clean_extreme_finite_values_are_supported():
    result = analyze(series([9e125, -9e125] * 18, source="extreme"))
    assert result["trustScore"] == 1
    assert result["findings"] == []
