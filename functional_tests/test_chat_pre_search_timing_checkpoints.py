# test_chat_pre_search_timing_checkpoints.py
"""
Functional test for chat pre-search timing diagnostics.
Version: 1.0.315
Implemented in: 1.0.315

Real Application Insights data for the chat route shows most of a turn's latency
(often 60-150+ seconds total) happens well before the first Cosmos-backed "thought"
is logged -- but ThoughtTracker doesn't exist until partway through the route (in
_initialize_assistant_response_tracking), so there was no visibility into where that
early time goes.

This test ensures both the non-streaming and streaming chat code paths log
"[CHAT_TIMING] <checkpoint>" diagnostics, with elapsed time since the request
started, at the following points: after settings/request parsing, after workspace
scope resolution, and immediately before/after assistant response tracking is
initialized. It also ensures each checkpoint is a plain, already-used log_event call
(not a new helper function name) so it doesn't break the project's AST-based route
test harnesses, which extract named functions from this file into an isolated
namespace and would raise NameError on any undefined name the extracted function
body references.
"""

from test_support.chat_sources import CHAT_SOURCES
from test_support.versioning import assert_app_version_at_least

IMPLEMENTED_IN_VERSION = "1.0.315"

EXPECTED_CHECKPOINTS = (
    "settings_and_request_parsed",
    "scope_resolved",
    "pre_response_tracking_init",
    "response_tracking_initialized",
)


def _route_source():
    return CHAT_SOURCES.read_text(encoding='utf-8')


def test_both_chat_paths_log_the_expected_checkpoints():
    """Both chat_api (non-streaming) and chat_stream_api (streaming) must emit
    each expected checkpoint at least once."""
    source = _route_source()

    for checkpoint in EXPECTED_CHECKPOINTS:
        marker = f'"[CHAT_TIMING] {checkpoint}"'
        count = source.count(marker)
        assert count >= 2, (
            f"Expected checkpoint {checkpoint!r} to appear at least twice "
            f"(non-streaming and streaming chat paths), found {count}."
        )

    # The streaming path's outer handler resolves scope once before entering its
    # inner generator, and the generator resolves it again -- both get a checkpoint.
    assert source.count('"[CHAT_TIMING] initial_scope_resolved"') == 1


def test_no_new_helper_function_was_introduced():
    """Checkpoints must be plain log_event(...) calls, not a new function name --
    a new name would not be in the AST-based route test harnesses' extraction
    allowlists and would raise NameError when they exec an isolated route function."""
    source = _route_source()
    assert '_log_chat_timing_checkpoint' not in source, (
        "Timing checkpoints must not depend on a new helper function name; "
        "inline log_event(...) calls instead, matching this file's existing style."
    )


def test_checkpoints_measure_elapsed_time_from_request_start():
    source = _route_source()
    # Each checkpoint call site computes elapsed_ms from request_start_time, the
    # same variable chat_api/chat_stream_api already set at the top of the request.
    assert source.count(
        'extra={"elapsed_ms": round((time.time() - request_start_time) * 1000, 1)}'
    ) >= len(EXPECTED_CHECKPOINTS) * 2 - 1  # minus 1: initial_scope_resolved has no streaming counterpart


def test_version_is_at_least_implementation_version():
    assert_app_version_at_least(IMPLEMENTED_IN_VERSION)


if __name__ == "__main__":
    import sys
    failures = []
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"{name}: PASSED")
            except Exception as exc:  # pragma: no cover - manual runner
                failures.append(name)
                print(f"{name}: FAILED ({exc})")
    sys.exit(0 if not failures else 1)
