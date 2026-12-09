# test_chat_history_fallback_reasoning_token_param_fix.py
#!/usr/bin/env python3
"""
Functional test for the history-only-answerability reasoning-model token param fix.
Version: 1.0.119
Implemented in: 1.0.119

`assess_history_only_answerability()` (route_backend_chats.py) is a fast-path check that
lets a chat response skip full document retrieval when the existing conversation history
already answers the question. It previously always sent `max_tokens` + `temperature=0`,
which reasoning models (the gpt-5/o1/o3/o4 family, including gpt-5.1) reject outright with
an HTTP 400 ("Unsupported parameter: 'max_tokens' is not supported with this model. Use
'max_completion_tokens' instead."). The exception was swallowed by the caller, so the fast
path silently never worked for any reasoning model -- every message fell through to the
full, multi-second document-manifest resolution instead.

This test is a literal source-text contract check (consistent with this project's existing
convention for route_backend_chats.py, e.g. test_message_metadata_loading_fix.py and
test_chat_retry_thought_tracker_init_fix.py) rather than a live behavioral call, since
exercising this function end-to-end requires faking the full guard_model_callable /
content-screening call chain. It asserts the function now branches on the same
gpt-5/o1/o3/o4 reasoning-model heuristic already used a few hundred lines below it in this
same file (for the older-history summary call), sending `max_completion_tokens` (no
temperature) to reasoning models and `max_tokens` + `temperature=0` to everything else.
"""

import os
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
APP_ROOT = os.path.join(REPO_ROOT, "application", "single_app")
for path in (REPO_ROOT, APP_ROOT):
    if path not in sys.path:
        sys.path.append(path)

from test_support.versioning import assert_app_version_at_least  # noqa: E402


def _read_assess_history_only_answerability_source():
    route_file = os.path.join(APP_ROOT, "route_backend_chats.py")
    with open(route_file, "r", encoding="utf-8") as handle:
        source = handle.read()

    start_marker = "def assess_history_only_answerability("
    start_index = source.find(start_marker)
    assert start_index != -1, "Expected to find assess_history_only_answerability()."

    next_def_index = source.find("\ndef ", start_index + len(start_marker))
    assert next_def_index != -1, "Expected another top-level def after this function."

    return source[start_index:next_def_index]


def test_reasoning_models_are_sent_max_completion_tokens_without_temperature():
    """A declared reasoning model must not receive max_tokens or temperature."""
    print("🔍 Validating the reasoning-model branch avoids max_tokens/temperature...")

    function_source = _read_assess_history_only_answerability_source()

    assert "is_reasoning_assessment_model" in function_source, (
        "Expected a reasoning-model detection branch, mirroring the heuristic already "
        "used for the older-history summary call later in this file."
    )
    assert "max_completion_tokens=180" in function_source, (
        "Expected the reasoning-model branch to use max_completion_tokens, which "
        "reasoning models (gpt-5/o1/o3/o4) require in place of max_tokens."
    )

    # The reasoning branch's own call must not also pass max_tokens/temperature, which
    # reasoning models reject outright. Isolate just that branch's call block.
    reasoning_branch_index = function_source.index("if is_reasoning_assessment_model:")
    else_index = function_source.index("else:", reasoning_branch_index)
    reasoning_branch_block = function_source[reasoning_branch_index:else_index]
    assert "max_tokens" not in reasoning_branch_block, (
        "The reasoning-model branch must not send max_tokens; reasoning models reject it."
    )
    assert "temperature" not in reasoning_branch_block, (
        "The reasoning-model branch must not send a non-default temperature; "
        "reasoning models only accept their default."
    )

    print("✅ Reasoning-model branch sends only max_completion_tokens.")


def test_non_reasoning_models_keep_the_original_max_tokens_behavior():
    """A non-reasoning (or undeclared) model must keep the original request shape."""
    print("🔍 Validating the non-reasoning branch is unchanged...")

    function_source = _read_assess_history_only_answerability_source()

    else_index = function_source.index("else:")
    else_block = function_source[else_index:]
    assert "max_tokens=180" in else_block
    assert "temperature=0" in else_block

    print("✅ Non-reasoning-model branch still sends max_tokens=180, temperature=0.")


def test_reasoning_detection_matches_the_established_heuristic_in_this_file():
    """The new detection must reuse this file's existing gpt-5/o1/o3/o4 prefix check."""
    print("🔍 Validating the detection heuristic matches the file's existing convention...")

    route_file = os.path.join(APP_ROOT, "route_backend_chats.py")
    with open(route_file, "r", encoding="utf-8") as handle:
        source = handle.read()

    occurrences = source.count('for prefix in ("gpt-5", "o1", "o3", "o4")')
    assert occurrences >= 2, (
        "Expected this exact reasoning-model prefix heuristic to appear at least twice: "
        "once in the pre-existing older-history summary call, and once in the new "
        "assess_history_only_answerability() fix. Found "
        f"{occurrences} occurrence(s)."
    )

    print("✅ Detection heuristic matches the file's established convention.")


def test_implementation_version():
    """Verify the application version includes this fix."""
    assert_app_version_at_least("1.0.119")


def run_tests():
    tests = [
        test_reasoning_models_are_sent_max_completion_tokens_without_temperature,
        test_non_reasoning_models_keep_the_original_max_tokens_behavior,
        test_reasoning_detection_matches_the_established_heuristic_in_this_file,
        test_implementation_version,
    ]
    results = []
    for test in tests:
        print(f"\n🧪 Running {test.__name__}...")
        try:
            test()
            results.append(True)
        except Exception as exc:
            print(f"❌ {test.__name__} failed: {exc}")
            import traceback

            traceback.print_exc()
            results.append(False)

    success = all(results)
    print(f"\n📊 Results: {sum(results)}/{len(results)} tests passed")
    return success


if __name__ == "__main__":
    success = run_tests()
    sys.exit(0 if success else 1)
