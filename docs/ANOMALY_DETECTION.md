# TRAC3R robust anomaly detection

Both paid routes run `trac3r-robust-v2` on timestamped scalar readings. Use a distinct `source` for each sensor and metric with its own units and sampling schedule. The detector evaluates each source independently, so two sensors can report at the same instant or operate at different scales.

Send up to 500 rows per request. For useful numerical coverage, send at least 12 recent observations per source where possible. The detector uses only the submitted window, so include enough history to represent normal behavior. The optional `algorithm` string is a client label. The response's `detectorVersion` identifies the detector that ran.

## What the detector checks

| Finding | Evidence | Suggested interpretation |
| --- | --- | --- |
| `invalid_observation` | A row has an unusable source or cannot enter the time-series analysis. The HTTP schema rejects missing or invalid required timestamps and values before payment. | Fix the source identifier or input data. |
| `duplicate_reading` | Multiple rows have the same source, instant, and value. | Check retransmission and ingestion deduplication. |
| `timestamp_conflict` | Multiple values for the same source and instant. | Reconcile the readings against the source of record. |
| `sampling_gap` | A time interval is substantially longer than the source's usual cadence. | Check for missing readings, outages, or changes to the schedule. |
| `point_outlier` | A reading departs abruptly from its local trend, upward or downward. | Inspect the measurement and adjacent samples. |
| `level_shift` | The baseline changes abruptly and stays separated across adjacent windows. | Check for a calibration change, process change, or sensor fault. |

Timestamps are normalized to UTC for comparison and sorted per source. Naive timestamps are treated as UTC. Reports retain the original one-based input row numbers. Identical duplicates contribute one sample to the model. A conflicting timestamp contributes to cadence, and its ambiguous values are excluded from numerical fitting.

### 1. Sampling cadence

For a source with at least four intervals, take the median positive interval `m` and the median absolute deviation `MAD = median(|interval − m|)`. Flag each interval `d` that exceeds the resulting cutoff.

```text
d > max(1.75 × m, m + 4 × 1.4826 × MAD)
```

The ratio handles perfectly regular schedules, and the dispersion term accommodates jitter. A detected gap splits the series so values on opposite sides use independent models.

### 2. Local trend and point outliers

For each candidate in a segment of at least six unique usable readings, take up to 11 nearby observations, including the candidate's time slot. Exclude the candidate from the fit. Estimate the trend slope `b` from the median slope between each pair of remaining readings.

```text
b = median((value[j] − value[i]) / (time[j] − time[i]))
expected = median(value[i] − b × (time[i] − candidate_time))
```

The second expression is the fitted value at the candidate time. Calculating against actual time supports uneven spacing. The local noise scale is the larger of `1.4826 × MAD` and `IQR / 1.349` of the detrended readings. The IQR is the 75th percentile minus the 25th percentile, using inclusive quartiles. A segment-wide noise estimate can increase that scale, as described below.

A point is a candidate outlier when the absolute residual exceeds the largest of five times the noise scale, 0.5% of the median absolute neighbor value, and a floating-point tolerance of eight units in the last place. A one-sided fit uses seven times the noise scale. For an interior point, the normalized error against the line through its two immediate neighbors must agree in direction and be at least the greater of 2.5 times the segment-wide noise and a quarter of the trend residual. This additional test helps distinguish a sharp excursion from a smooth bend. A residual above twice the main cutoff is high severity.

### 3. Sustained level shifts

For a candidate boundary with five usable readings on each side, fit one common slope from within-window pairs. Excluding pairs that cross the boundary keeps the suspected step out of the slope estimate. Subtract the fitted trend and compare the two window medians `left` and `right`.

A level shift requires separation above the largest of six times the noise scale, 2% of the median absolute reading in the two windows, and an eight-unit floating-point tolerance. The local scale is calculated from the combined residuals about each side's median. The boundary jump must agree in direction and be at least half the median separation and four times the segment-wide noise. At least four out of five readings on each side must lie on their own side of the midpoint of the two medians.

A weaker candidate less than five observations from a stronger split is suppressed. Strength is the ratio of the median separation to its cutoff. Ties favor the earlier split. Accepted boundaries split the series before point detection to avoid a burst of point flags around a sustained change.

### 4. Segment-wide noise estimate

For segments with at least 12 readings, compute a normalized interpolation error for each interior observation. The variable `w` denotes its fractional time position between the adjacent observations.

```text
predicted = (1 − w) × left_value + w × right_value
innovation = (observed − predicted) / sqrt(1 + w² + (1 − w)²)
```

The denominator expresses interpolation errors on the scale of one reading under independent equal-variance measurement noise. The robust dispersion of these innovations is a lower bound on the local noise scale. This prevents a small local window with tightly clustered residuals from setting an unrealistically sensitive threshold. Shorter segments rely on the local scale. The level-shift check computes this estimate before splitting on shifts, and the point check computes it separately within each resulting segment.

## Reading the response

- `status` is `flagged` when at least one finding exists. `verified` means the checks that ran found no issue. Check `coverage` before acting on that status, especially for short or highly fragmented series.
- `trustScore` is a deterministic ranking heuristic. Clean runs score 1. Otherwise let `p` be 0.40 if any finding is high severity or 0.20 otherwise. Let `f` be the fraction of input rows cited by any finding, counting overlapping rows once. The score is `round(max(0, 1 − p − 0.60 × sqrt(f)), 2)`. A gap cites both boundary rows. A level shift cites the five observations providing evidence after the boundary. The score has no probability or confidence interpretation.
- `findings` provides codes, severities, source names, and row numbers. `observed` and `expected` are decimal strings rounded to six significant digits. They are in seconds for gaps, reading units for point outliers, and trend-adjusted reading units at the boundary for shifts. Structural findings use `null` for these metrics.
- `flags` contains a matching human-readable description for each displayed finding. Results return at most 20 findings, with high severity first and original row order as the next sort key. A finding includes at most eight row numbers. `findingCount` and `affectedRows` retain the respective uncapped counts.
- `coverage.rows` is the input row count. `coverage.sources` counts sources with a usable observation. `cadenceEvaluatedSources` counts sources with at least four intervals between unique timestamps. `levelShiftEvaluatedSources` counts sources with enough usable readings on both sides of any candidate split within a gap-free segment. `pointScoredRows` counts unique, usable readings evaluated for point outliers after excluding conflicts and splitting on gaps and shifts.

This finding comes from a drop to `-22` in a regularly sampled 25-row series otherwise at `10`.

```json
{
  "kind": "point_outlier",
  "severity": "high",
  "source": "pump-a",
  "rows": [13],
  "affectedRows": 1,
  "observed": "-22",
  "expected": "10"
}
```

A paid response stores the dataset and the report. The proof hash is SHA-256 over a compact, key-sorted Python JSON object with keys `dataset` and `report`. It uses the schema-normalized request rows in submitted order and the response fields except `hash`. The dataset normalization uses the same timestamp and float serialization as the API's request model. Existing proof hashes remain available through `GET /verify/{hash}`.

## Validate on your data

Replay known-good periods first. Check the coverage and review flagged rows, then inject a known gap, drop, and step to see what the detector catches at your sampling rate. Use stable source identifiers across each window. Scheduled gaps, regime changes, and seasonal behavior may produce findings. Slow drift, coordinated changes affecting most of a window, and replays with rewritten timestamps can escape these checks. Correlation across sources and domain-specific physical limits require separate checks.

During development, each of the following used 100 synthetic single-source windows of 60 observations at one-second intervals. Each window used Python's `Random(seed).gauss(0, 1)` with seeds 0 through 99. The noisy linear baseline was `100 + 0.3 × i + noise`, the stationary baseline was `noise`, and the periodic baseline was `100 + 5 × sin(i / 4) + 0.4 × noise`. The two injected cases used the noisy linear baseline.

| Scenario | Result |
| --- | ---: |
| Noisy linear controls with any finding | 2 / 100 |
| Stationary Gaussian controls with any finding | 2 / 100 |
| Noisy periodic controls with any finding | 6 / 100 |
| Eight-unit drop at row 31 located as a point outlier | 92 / 100 |
| Eight-unit step starting at row 31 located as a level shift | 82 / 100 |

These are synthetic checks of the implemented rules. Validate thresholds and coverage against your own operating conditions before relying on the result for automated decisions.

## References

- [NIST guide to robust scale estimators](https://www.itl.nist.gov/div898/handbook/eda/section3/eda356.htm)
- [Sen, 1968. Median pairwise slope estimation](https://doi.org/10.1080/01621459.1968.10480934)
- [Fried, 2007. Robust moving-window level-shift detection](https://eldorado.tu-dortmund.de/items/ed894584-6eac-4fb8-bb41-30d069fbe9f3)
