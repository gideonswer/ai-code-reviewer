import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_PATH", ":memory:")

EXAMPLE_DIFF = (ROOT / "examples" / "payments.diff").read_text()


class FakeProvider:
    """Stands in for Gemini or Groq and returns a canned JSON review."""

    name = "fake"
    model = "fake-model"

    def __init__(self, response=None, error=None):
        self.response = response if response is not None else {"summary": "Looks risky.", "comments": []}
        self.error = error
        self.calls = []

    async def complete_json(self, system, user):
        self.calls.append(user)
        if self.error:
            raise self.error
        return self.response


@pytest.fixture
def example_diff():
    return EXAMPLE_DIFF
