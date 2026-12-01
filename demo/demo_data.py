"""Load the sample datasets shared with the browser demo."""
from __future__ import annotations

import json
from pathlib import Path

_fixture = Path(__file__).resolve().parents[1] / "frontend" / "datasets.json"
_datasets = json.loads(_fixture.read_text(encoding="utf-8"))
clean_dataset = _datasets["clean"]
tampered_dataset = _datasets["tampered"]
