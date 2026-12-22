import sys
from pathlib import Path

EVALS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVALS))
sys.path.insert(0, str(EVALS.parent / "crawl4ai-service"))


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def no_tracing(monkeypatch):
    """Unit tests never send traces, even if the shell exports Langfuse keys."""
    for var in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)
