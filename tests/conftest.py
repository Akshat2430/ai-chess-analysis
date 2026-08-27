import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analyze import analyze  # noqa: E402


@pytest.fixture
def fixture_dir() -> Path:
    return ROOT


@pytest.fixture
def opera_enriched():
    """The committed opera_eval.json, re-run through analyze() so tests exercise
    the current judgment logic rather than trusting stale committed labels."""
    raw = json.loads((ROOT / "opera_eval.json").read_text())
    return analyze(raw)
