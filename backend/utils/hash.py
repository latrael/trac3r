"""Hash the normalized request dataset and the complete verification report."""
from __future__ import annotations

import hashlib
import json


def generate_hash(dataset: list[dict], report: dict) -> str:
    encoded = json.dumps(
        {"dataset": dataset, "report": report},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return "0x" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()
