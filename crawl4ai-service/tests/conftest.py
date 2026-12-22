import pytest


@pytest.fixture(autouse=True)
def no_tracing(monkeypatch):
    """main.py loads the repo-root .env at import, which may hold real Langfuse
    keys. Tests must never send traces, and must not depend on tracing."""
    for var in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)
