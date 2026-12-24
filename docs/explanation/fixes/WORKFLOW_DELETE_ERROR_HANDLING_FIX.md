# Workflow Delete Error Handling Fix

## Overview

Broadens the exception handling around both workflow-delete routes so that
any unexpected failure during cleanup returns a safe JSON error response
instead of Flask's raw, unhandled-exception HTML page.

**Version**: 1.0.313
**Dependencies**: `route_backend_workflows.py`

## Issue Description

A user reported receiving a generic Flask "500 Internal Server Error" HTML
page when attempting to delete a group workflow, instead of the app's normal
JSON error response.

### Root Cause

`delete_user_workflow` and `delete_group_workflow_route`
(`route_backend_workflows.py`) each wrapped their delete call
(`delete_personal_workflow` / `delete_group_workflow`) in
`except WORKFLOW_DELETE_FAILURE_ERRORS as exc:` — a narrow whitelist of
exactly 6 exception types (`AnalysisWorkUnitConflictError`, `AzureError`,
`RuntimeUnavailable`, `WorkflowResultIntegrityError`,
`WorkflowResultStorageUnavailableError`, `WorkflowRuntimeConflict`). Any
other exception type escaping the underlying Cosmos/blob cleanup — which, by
design, lets non-whitelisted SDK errors propagate so callers retain the run
history — produced an unhandled exception and Flask's default error page.

The exact exception the user hit was never confirmed (no server traceback
was available), but the fix addresses the entire class of problem rather
than one specific cause. Two investigated-and-ruled-out hypotheses:
`tombstone()`'s internal `RuntimeConflict` is the *same class* as
`WorkflowRuntimeConflict` (a direct alias, not a gap), and
`azure.cosmos.exceptions.CosmosHttpResponseError` already subclasses
`azure.core.exceptions.AzureError`, so Cosmos SDK errors were already
covered by the whitelist.

## Technical Details

### Files Modified

- `application/single_app/route_backend_workflows.py`
- `functional_tests/test_workflow_delete_recovery_routes.py`

### Code Changes

- `delete_user_workflow`: `except WORKFLOW_DELETE_FAILURE_ERRORS as exc:` →
  `except Exception as exc:`.
- `delete_group_workflow_route`: same change.
- `WORKFLOW_DELETE_FAILURE_ERRORS` is left defined (still referenced by name
  by the existing AST-based test harness in
  `test_workflow_delete_recovery_routes.py`), even though the routes
  themselves no longer use it to filter.
- `_workflow_delete_failure_response()` is unchanged: it already logs the
  real exception type and a full server-side traceback
  (`exceptionTraceback=True`) and returns the same fixed public message
  (`WORKFLOW_DELETE_FAILED_MESSAGE`) regardless of which exception type was
  caught, so broadening the catch clause loses no differentiated messaging.

### Testing

Extended the existing parametrized test
`test_delete_failures_are_safe_json_and_retryable` in
`functional_tests/test_workflow_delete_recovery_routes.py` with a new case,
`"unexpected": KeyError("PRIVATE PROVIDER DETAILS")` — a type that was never
covered by the old whitelist — to prove the broadened handling now returns a
safe JSON error for it too.

Before this fix (route change only, test file unmodified): 43 passed.
After adding the new "unexpected" case: 45 passed (runs across both
`user`/`owner` and `group`/`group-one` scope parametrizations).

### Impact

- Any delete failure, known or not, now returns a clean JSON error
  (`WORKFLOW_DELETE_FAILED_MESSAGE`, HTTP 500) instead of Flask's generic
  HTML error page.
- Full diagnostic detail (exception type, traceback) is still captured
  server-side via existing logging — nothing is lost for future debugging.
- No change in behavior for the 6 previously-whitelisted exception types.

## Validation

- 45/45 tests pass in `test_workflow_delete_recovery_routes.py`.
- No differentiated messaging existed to preserve or lose; verified via
  code reading that `_workflow_delete_failure_response()`'s output is
  identical regardless of caught exception type.
