# test_chat_stream_response_tracking_skips_redundant_read.py
#!/usr/bin/env python3
"""
Functional test for skipping the redundant user-message re-read before streaming.
Version: 1.0.118
Implemented in: 1.0.118

Diagnosis (see docs/explanation/fixes/CHAT_STREAM_REDUNDANT_MESSAGE_READ_FIX.md) found
that /api/chat/stream's generate() calls _initialize_assistant_response_tracking(), which
re-reads the user message it (or a retry/edit flow) just wrote/loaded moments earlier from
Cosmos, purely to recover user_info/thread_id/previous_thread_id the caller already holds
in local variables. This test ensures passing known_response_context skips that Cosmos read
entirely and returns the supplied values unchanged, while the default (no
known_response_context) behavior -- used by the other three call sites of this shared
helper -- is unchanged.
"""

import os
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
APP_ROOT = os.path.join(REPO_ROOT, "application", "single_app")
for path in (REPO_ROOT, APP_ROOT):
    if path not in sys.path:
        sys.path.append(path)

from test_support.versioning import assert_app_version_at_least  # noqa: E402

import route_backend_chats as chat_routes  # noqa: E402


def test_known_response_context_skips_the_cosmos_read(monkeypatch):
    """A supplied known_response_context must be returned as-is, with no read attempted."""
    print("🔍 Validating known_response_context bypasses _load_user_message_response_context...")

    def _fail_if_called(*_args, **_kwargs):
        raise AssertionError(
            "_load_user_message_response_context must not be called when the caller "
            "already supplied known_response_context."
        )

    monkeypatch.setattr(chat_routes, "_load_user_message_response_context", _fail_if_called)

    known_context = {
        "user_info": {"user_id": "u1", "display_name": "Test User"},
        "thread_id": "thread-abc",
        "previous_thread_id": "thread-prior",
    }

    assistant_message_id, thought_tracker, assistant_thread_attempt, response_message_context = (
        chat_routes._initialize_assistant_response_tracking(
            conversation_id="conv-1",
            user_message_id="conv-1_user_1",
            current_user_thread_id="thread-abc",
            previous_thread_id="thread-prior",
            retry_thread_attempt=None,
            is_retry=False,
            user_id="u1",
            assistant_message_id="conv-1_assistant_1",
            settings={},
            known_response_context=known_context,
        )
    )

    assert assistant_message_id == "conv-1_assistant_1"
    assert assistant_thread_attempt == 1
    assert response_message_context == known_context
    assert response_message_context is known_context
    assert thought_tracker.thread_id == "thread-abc"

    print("✅ known_response_context was used verbatim; no Cosmos read was attempted.")


def test_default_behavior_still_reads_when_context_not_supplied(monkeypatch):
    """Existing call sites that do not pass known_response_context are unaffected."""
    print("🔍 Validating the default (no known_response_context) path still reads...")

    calls = []

    def _record_call(**kwargs):
        calls.append(kwargs)
        return {
            "user_info": {"user_id": "u2"},
            "thread_id": kwargs["fallback_thread_id"],
            "previous_thread_id": kwargs["fallback_previous_thread_id"],
        }

    monkeypatch.setattr(chat_routes, "_load_user_message_response_context", _record_call)

    _assistant_message_id, _thought_tracker, _assistant_thread_attempt, response_message_context = (
        chat_routes._initialize_assistant_response_tracking(
            conversation_id="conv-2",
            user_message_id="conv-2_user_1",
            current_user_thread_id="thread-xyz",
            previous_thread_id="thread-xyz-prior",
            retry_thread_attempt=None,
            is_retry=False,
            user_id="u2",
            assistant_message_id="conv-2_assistant_1",
            settings={},
            # known_response_context omitted: default behavior must be unchanged.
        )
    )

    assert len(calls) == 1, "Expected exactly one call to _load_user_message_response_context."
    assert calls[0]["conversation_id"] == "conv-2"
    assert calls[0]["user_message_id"] == "conv-2_user_1"
    assert response_message_context == {
        "user_info": {"user_id": "u2"},
        "thread_id": "thread-xyz",
        "previous_thread_id": "thread-xyz-prior",
    }

    print("✅ Default path (no known_response_context) still reads as before.")


def test_streaming_call_site_supplies_known_response_context():
    """Verify /api/chat/stream's generate() passes known_response_context through."""
    print("🔍 Validating the streaming route wires known_response_context...")

    route_file = os.path.join(APP_ROOT, "route_backend_chats.py")
    with open(route_file, "r", encoding="utf-8") as handle:
        source = handle.read()

    stream_marker = "@bp.route('/api/chat/stream', methods=['POST'])"
    stream_index = source.find(stream_marker)
    assert stream_index != -1, "Expected to find the /api/chat/stream route definition."

    stream_source = source[stream_index:]
    init_marker = "_initialize_assistant_response_tracking("
    init_index = stream_source.find(init_marker)
    assert init_index != -1, "Expected the streaming generator to call the shared helper."

    # Bound the search to this specific call's argument list, not any later code.
    call_block = stream_source[init_index:init_index + 1200]
    assert "known_response_context={" in call_block, (
        "Expected the streaming call site to pass known_response_context, so it does not "
        "re-read the user message it just wrote/loaded in this same request."
    )
    assert "'user_info': user_metadata.get('user_info')" in call_block
    assert "'thread_id': current_user_thread_id" in call_block
    assert "'previous_thread_id': previous_thread_id" in call_block

    print("✅ Streaming call site supplies known_response_context.")


def test_implementation_version():
    """Verify the application version includes this fix."""
    assert_app_version_at_least("1.0.118")


def run_tests():
    import unittest.mock

    tests = [
        ("test_known_response_context_skips_the_cosmos_read", test_known_response_context_skips_the_cosmos_read),
        (
            "test_default_behavior_still_reads_when_context_not_supplied",
            test_default_behavior_still_reads_when_context_not_supplied,
        ),
        ("test_streaming_call_site_supplies_known_response_context", test_streaming_call_site_supplies_known_response_context),
        ("test_implementation_version", test_implementation_version),
    ]
    results = []
    for name, test in tests:
        print(f"\n🧪 Running {name}...")
        try:
            if "monkeypatch" in test.__code__.co_varnames[: test.__code__.co_argcount]:
                with unittest.mock.patch.object(chat_routes, "_load_user_message_response_context"):
                    pass  # placeholder import guard; real monkeypatch requires pytest
                raise RuntimeError("Run this file under pytest to exercise monkeypatch-based tests.")
            test()
            results.append(True)
        except Exception as exc:
            print(f"❌ {name} failed: {exc}")
            import traceback

            traceback.print_exc()
            results.append(False)

    success = all(results)
    print(f"\n📊 Results: {sum(results)}/{len(results)} tests passed")
    return success


if __name__ == "__main__":
    success = run_tests()
    sys.exit(0 if success else 1)
