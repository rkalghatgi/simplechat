# Global Agent Action-Load Resilience Fix

## Overview

Hardens Semantic Kernel startup so that a broken globally-selected agent (one
whose `actions_to_load` references an action that no longer exists, or that
fails to load for any other reason) degrades the app to kernel-only chat
instead of crashing every single request, including health checks.

**Version**: 1.0.313
**Dependencies**: `semantic_kernel_loader.py`, `action_runtime_contracts.py`
(`ActionLoadRequired`), `functions_m365_approvals.py` (`M365PolicyError`)

## Issue Description

`initialize_application()` (`app.py`) calls `initialize_semantic_kernel()`
with no guard around the single-agent "global" branch of
`load_semantic_kernel()`. If the globally-selected agent's
`actions_to_load` references an action ID that no longer exists in the
global/group/personal actions container, `load_single_agent_for_kernel()`
raises `ActionLoadRequired` — part of a family of "needs interactive
resolution" exceptions normally meant to pause a live chat turn and prompt
the user. At startup there is no interactive turn to resolve into, so the
exception propagated uncaught through `app.py`'s `@app.before_request` hook
(`ensure_application_initialized()`), crashing **every** request to the app
(including `/external/healthcheck`) until an admin fixed the underlying data.

This was observed in production: the `hulk-yamcs` global agent had a
dangling action reference, and the app returned 500 on every request until
the broken Cosmos DB data was corrected directly. Because
`initialize_application()` only sets its `_app_initialized` flag after
everything succeeds, the broken state also caused a fresh Cosmos settings
read to be retried on every incoming request — which is why fixing the data
alone (no restart) was enough to self-heal the live app, but also meant the
outage lasted for the full window before anyone intervened.

### Root Cause

No exception handling existed around the global agent's
`load_single_agent_for_kernel(...)` call in the single-agent branch of
`load_semantic_kernel()`. The multi-agent/orchestrator branch of the same
function already had this exact resilience pattern
(`except M365PolicyError: raise` / `except Exception: log_event(...)`
around orchestrator construction) — only the single-agent global branch was
missing it.

## Technical Details

### Files Modified

- `application/single_app/semantic_kernel_loader.py`

### Code Changes

- Added `_register_global_model_only_service(kernel, settings)`, a new
  module-level helper extracted from the pre-existing "no global agent
  configured" kernel-only fallback block. It registers a bare
  `AzureChatCompletion` service on the kernel with no agent or tools, so
  basic chat keeps working.
- The single-agent global branch's `load_single_agent_for_kernel(...)` call
  is now wrapped in:
  - `except M365PolicyError: raise` — preserves the existing convention
    that M365 policy failures must still halt startup.
  - `except ActionLoadRequired as e:` — logs the agent name/ID and
    `e.failures`, then falls back to kernel-only mode via the shared
    helper.
  - `except Exception as e:` — broad catch-all for any other load failure,
    same fallback.
- The pre-existing "no global agent configured at all" path now calls the
  same shared helper instead of duplicating the registration logic inline.

### Testing

New test file: `functional_tests/test_global_agent_action_load_resilience.py`
(3 tests, AST/source-text contract style consistent with
`test_semantic_kernel_startup_without_request_context.py`):

- `test_global_agent_load_is_wrapped_and_degrades_gracefully` — confirms the
  global-agent branch has a `try:` before the
  `load_single_agent_for_kernel(` call, an `except M365PolicyError` clause
  containing `raise`, a dedicated `except ActionLoadRequired` clause, at
  least 2 calls to `_register_global_model_only_service(` within the
  except handling, and a broad `except Exception` clause.
- `test_fallback_helper_is_shared_with_the_no_agent_path` — confirms the
  "no global agent configured" path reuses the same helper rather than
  duplicating the registration logic.
- `test_version_is_at_least_implementation_version` — version gate.

Full regression run (67 tests, including the new file plus
`test_semantic_kernel_startup_without_request_context.py`,
`test_semantic_kernel_operation_consistency.py`,
`test_chat_semantic_kernel_return_contract.py`,
`test_global_agent_chat_selection_visibility.py`,
`test_global_agent_scope_gate.py`,
`test_global_agents_default_selection_startup.py`, and the workflow-delete
suite) — all passed, no regressions.

### Impact

- A broken globally-selected agent no longer crashes every request. The app
  starts successfully in kernel-only mode (basic chat, no agent/tools) and
  logs the failure for an admin to investigate.
- **Trade-off**: because `initialize_application()` now succeeds on the
  first attempt, `_app_initialized` becomes `True` and the previous
  accidental "retry every request" self-heal no longer happens. After an
  admin fixes a broken agent's configuration, the app needs a restart to
  pick it up — consistent with this codebase's existing settings
  hot-reload story for other configuration changes.
- No change to per-user/group-mode plugin loading (already lazy, per-request,
  not part of this startup path) or to the orchestrator/multi-agent branch
  (already resilient).

## Validation

- All 3 new tests pass.
- Full related regression suite (67 tests across 8 files) passes with no
  regressions.
- Manual verification recommended before relying on this in a new
  environment: point a test global agent's `actions_to_load` at a
  non-existent action ID, restart the app, and confirm
  `/external/healthcheck` returns `200` instead of crashing.
