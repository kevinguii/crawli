"""tracing.py must be a transparent no-op when Langfuse isn't configured."""
import asyncio

import tracing


def test_disabled_without_keys():
    assert tracing.enabled() is False
    assert tracing.current_trace_id() is None
    assert tracing.trace_url("abc") is None


def test_observe_is_a_pass_through_when_disabled():
    @tracing.observe("sync_step")
    def add(a, b):
        tracing.update_span(output={"sum": a + b})  # must not raise
        return a + b

    @tracing.observe("async_step", as_type="generation")
    async def double(x):
        tracing.update_generation(usage_details={"input": 1})
        return 2 * x

    assert add(2, 3) == 5
    assert asyncio.run(double(4)) == 8
    assert add.__name__ == "add"  # functools.wraps: FastAPI still sees the real signature


def test_trace_attributes_and_flush_are_noops():
    with tracing.trace_attributes(environment="eval", tags=["x"]):
        pass
    tracing.score(None, "eval_pass", 1)
    tracing.flush()
