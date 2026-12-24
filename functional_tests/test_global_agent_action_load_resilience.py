#!/usr/bin/env python3
# test_global_agent_action_load_resilience.py
"""
Functional test for the global-agent action-load crash resilience fix.
Version: 1.0.313
Implemented in: 1.0.313

A production incident showed that when the globally-selected agent references an action
that no longer exists (e.g. it was deleted after the agent was configured), loading it at
startup raised ActionLoadRequired uncaught, out of initialize_semantic_kernel() and through
the @app.before_request hook -- crashing every single request to the app, including health
checks, until the stale reference was fixed directly in Cosmos. Nothing in the code
prevented this from happening again for any other agent.

This is a literal source-text contract test, consistent with this project's existing
convention for semantic_kernel_loader.py (see
test_semantic_kernel_startup_without_request_context.py), since exercising this deep in the
real Semantic Kernel / Cosmos stack is impractical to mock meaningfully. It asserts that the
single-agent ("global") branch of load_semantic_kernel() now mirrors the resilience pattern
the multi-agent/orchestrator branch already had: catch the agent-load failure, degrade to a
kernel-only (model-only, no tools) fallback instead of propagating, while still letting a
genuine M365PolicyError halt startup as before.
"""

import ast
import os
import sys
import traceback
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "application" / "single_app"
LOADER_FILE = APP_DIR / "semantic_kernel_loader.py"

sys.path.insert(0, str(REPO_ROOT / "functional_tests"))
sys.path.insert(0, str(APP_DIR))

from test_support.versioning import assert_app_version_at_least  # noqa: E402

IMPLEMENTED_IN_VERSION = "1.0.313"
FALLBACK_HELPER = "_register_global_model_only_service"


def _load_semantic_kernel_source():
    source = LOADER_FILE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "load_semantic_kernel":
            return ast.get_source_segment(source, node), source
    raise AssertionError("Expected to find def load_semantic_kernel(...) in semantic_kernel_loader.py")


def test_global_agent_load_is_wrapped_and_degrades_gracefully():
    """The single-agent global branch must catch load failures and fall back, not crash."""
    print("🔍 Validating the global-agent load is wrapped with a graceful fallback...")

    function_source, _ = _load_semantic_kernel_source()

    assert "load_single_agent_for_kernel(" in function_source, (
        "Expected load_semantic_kernel() to still call load_single_agent_for_kernel() "
        "for the globally-selected agent."
    )

    try_index = function_source.index("try:")
    call_index = function_source.index("load_single_agent_for_kernel(")
    assert try_index < call_index, (
        "Expected a try block to wrap the load_single_agent_for_kernel() call for the "
        "global agent, so a load failure does not propagate uncaught through startup."
    )

    except_block = function_source[call_index:]

    assert "except M365PolicyError" in except_block, (
        "A genuine M365PolicyError must still halt startup (unchanged from the existing "
        "orchestrator-branch precedent), not be silently swallowed."
    )
    m365_index = except_block.index("except M365PolicyError")
    m365_clause_end = except_block.index("except", m365_index + 1)
    m365_clause = except_block[m365_index:m365_clause_end]
    assert "raise" in m365_clause, (
        "except M365PolicyError must re-raise, exactly like the existing orchestrator "
        "branch's precedent."
    )

    assert "except ActionLoadRequired" in except_block, (
        "Expected a dedicated ActionLoadRequired handler: this is exactly the exception "
        "that crashed the app in the hulk-yamcs incident, and deserves a specific, "
        "actionable log message rather than falling into a generic catch-all."
    )

    assert except_block.count(f"{FALLBACK_HELPER}(") >= 2, (
        f"Expected both the ActionLoadRequired handler and a broader Exception handler to "
        f"call {FALLBACK_HELPER}(kernel, settings) to degrade to kernel-only mode, instead "
        "of leaving the app in a crashed or undefined state."
    )

    assert "except Exception" in except_block, (
        "Expected a broad Exception handler as well, mirroring the existing orchestrator "
        "branch's own catch-all precedent -- any other unexpected agent-load failure "
        "(not just ActionLoadRequired) must not crash startup either."
    )

    print("✅ Global-agent load is wrapped with M365PolicyError re-raise, a dedicated "
          "ActionLoadRequired handler, and a broad Exception handler, both degrading "
          "to kernel-only mode.")


def test_fallback_helper_is_shared_with_the_no_agent_path():
    """The pre-existing 'no global agent configured' path must use the same helper."""
    print("🔍 Validating the fallback helper is reused by the existing no-agent path...")

    function_source, full_source = _load_semantic_kernel_source()

    assert f"def {FALLBACK_HELPER}(" in full_source, (
        f"Expected {FALLBACK_HELPER}() to be defined at module level in semantic_kernel_loader.py."
    )

    no_agent_marker = "No global_selected_agent found. Proceeding in kernel-only mode."
    assert no_agent_marker in function_source, (
        "Expected the existing 'no global agent configured' log line to still be present."
    )
    no_agent_index = function_source.index(no_agent_marker)
    no_agent_tail = function_source[no_agent_index:no_agent_index + 400]
    assert f"{FALLBACK_HELPER}(" in no_agent_tail, (
        f"Expected the no-agent-configured path to also call {FALLBACK_HELPER}(kernel, "
        "settings), reusing the exact same kernel-only registration as the new failure "
        "fallback, instead of duplicating the AzureChatCompletion registration inline."
    )

    print("✅ The no-agent-configured path reuses the same shared fallback helper.")


def test_version_is_at_least_implementation_version():
    """The application version must be at least the version this fix shipped in."""
    print("🔍 Testing application version...")
    app_version = assert_app_version_at_least(
        IMPLEMENTED_IN_VERSION,
        reason="Global-agent action-load crash resilience fix shipped in this version.",
    )
    print(f"✅ Application version {app_version} is at least {IMPLEMENTED_IN_VERSION}.")


def run_tests():
    tests = [
        test_global_agent_load_is_wrapped_and_degrades_gracefully,
        test_fallback_helper_is_shared_with_the_no_agent_path,
        test_version_is_at_least_implementation_version,
    ]
    results = []
    for test in tests:
        print(f"\n🧪 Running {test.__name__}...")
        try:
            test()
            results.append(True)
        except Exception as exc:
            print(f"❌ {test.__name__} failed: {exc}")
            traceback.print_exc()
            results.append(False)

    print(f"\n📊 Results: {sum(results)}/{len(results)} tests passed")
    return all(results)


if __name__ == "__main__":
    success = run_tests()
    sys.exit(0 if success else 1)
