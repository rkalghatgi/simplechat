# test_chat_grounded_history_preflight_dedup.py
"""
Functional test for deduping the grounded follow-up history preflight.
Version: 1.0.314
Implemented in: 1.0.314

On a grounded follow-up turn (one with ``prior_grounded_document_refs``), the chat
route's preflight block already fetches the full conversation from Cosmos and builds
history segments -- including a "summarize older history" completion call, when that
setting is enabled -- to run the history-only answerability check. Moments later, the
FINAL history preparation step re-fetched the *same* conversation from Cosmos and
re-built the *same* history segments (re-running the summary completion a second time)
to actually construct the API call's history. This duplicated a full Cosmos round trip
and, when summarization was on, a full extra Azure OpenAI completion call, on every
grounded follow-up turn, for identical input.

This test ensures the FINAL history preparation step reuses the preflight's
already-computed messages/history segments instead of recomputing them, in both the
non-streaming and the streaming chat code paths.
"""

from test_support.chat_sources import CHAT_SOURCES
from test_support.versioning import assert_app_version_at_least

IMPLEMENTED_IN_VERSION = "1.0.314"


def _route_source():
    return CHAT_SOURCES.read_text(encoding='utf-8')


def test_preflight_blocks_capture_reusable_history_segments():
    """Both preflight blocks (non-streaming and streaming) must stash their
    already-fetched messages and already-built history segments for reuse."""
    source = _route_source()

    assert source.count('reusable_preflight_all_messages = preflight_messages') == 2, (
        "Expected the preflight messages to be captured for reuse in both the "
        "non-streaming and streaming chat code paths."
    )
    assert source.count('reusable_preflight_history_segments = preflight_history_segments') == 2, (
        "Expected the preflight history segments to be captured for reuse in both "
        "the non-streaming and streaming chat code paths."
    )
    # Declared (reset to None) before each preflight block runs, so the final step
    # has a safe, well-defined fallback when the preflight didn't run or failed.
    assert source.count('reusable_preflight_all_messages = None') == 2
    assert source.count('reusable_preflight_history_segments = None') == 2


def test_final_history_prep_reuses_preflight_result_instead_of_refetching():
    """The FINAL history preparation step must check for a reusable preflight
    result before falling back to its own Cosmos fetch + summarization call."""
    source = _route_source()

    reuse_check = (
        'if reusable_preflight_history_segments is not None '
        'and reusable_preflight_all_messages is not None:'
    )
    assert source.count(reuse_check) == 2, (
        "Expected both the non-streaming and streaming FINAL history preparation "
        "blocks to check for a reusable preflight result before refetching."
    )

    reuse_assignment = (
        'all_messages = reusable_preflight_all_messages\n'
    )
    assert source.count(reuse_assignment) == 2, (
        "Expected both FINAL history preparation blocks to assign from the "
        "reused preflight messages when available."
    )


def test_fallback_path_is_preserved_for_non_grounded_turns():
    """When there's nothing to reuse (e.g. no prior grounded document refs, or the
    preflight block failed), the original Cosmos fetch + summarization call must
    still run -- this dedup must not remove the fallback behavior."""
    source = _route_source()

    # The original fetch-and-build call is still present, just now inside an "else"
    # branch guarded by the reuse check, once per code path.
    assert source.count(
        'all_messages_query = "SELECT * FROM c WHERE c.conversation_id = @conv_id ORDER BY c.timestamp ASC"'
    ) == 2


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
