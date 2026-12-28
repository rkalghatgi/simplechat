# App Settings Request-Scoped Cache Fix

## Overview

Dedupes repeated, independent `get_settings()` calls made within a single
Flask request so the single `app_settings` Cosmos document is read once per
request instead of hundreds of times.

**Version**: 1.0.317
**Dependencies**: `functions_settings.py`

## Issue Description

Live `app_live.log` data from a single chat turn showed **300+** occurrences
of a Cosmos read against `colls/settings/docs/app_settings` in one request.
`get_settings()` is called from 636 call sites across the codebase (per
`grep`), and many of those sites are nested helpers invoked multiple times
per request (e.g. once per plugin, once per routing decision, once per
citation check) — each one independently round-tripping to Cosmos/Redis for
a document that cannot have changed mid-request.

### Root Cause

`get_settings()` had no caching at all: every call, regardless of caller or
how recently another caller in the very same request had already fetched
the document, did a full store read.

## Technical Details

### Files Modified

- `application/single_app/functions_settings.py`

### Code Changes

- Added `APP_SETTINGS_REQUEST_CACHE_ATTR = "simplechat_app_settings_request_cache"`,
  alongside the pre-existing `USER_SETTINGS_REQUEST_CACHE_ATTR`.
- Added four helpers mirroring the existing, already-reviewed per-user
  settings request cache (`_get_request_cached_user_settings` /
  `_set_request_cached_user_settings` / `_delete_request_cached_user_settings`):
  `_get_app_settings_request_cache()`, `_get_request_cached_app_settings()`,
  `_set_request_cached_app_settings(doc)`, `_delete_request_cached_app_settings()`.
  These store a single cached settings `dict` on Flask's `g` for the
  lifetime of the current request only, reusing the existing
  `_clone_user_settings_doc(doc)` helper (a generic deep-copy) for the same
  copy-safety reason it already exists: `CosmosDict` shares a response-headers
  object across reads, so returning/caching a live reference risks an
  "OrderedDict mutated during iteration" bug.
- `get_settings(use_cosmos=False, include_source=False)`: a plain,
  no-argument call (`cacheable = not use_cosmos and not include_source`)
  now checks the request cache first, and populates it on a successful
  fetch. A caller that passes `use_cosmos=True` (an explicit
  authoritative/bypass read) or `include_source=True` is never served from
  or written to this cache — those callers are asking for something other
  than "the normal cached view."
- `update_settings(new_settings, *, expected_etag=None)`: calls
  `_delete_request_cached_app_settings()` on its success path, so a
  `get_settings()` call later in the *same* request (e.g. the route handler
  returning the just-saved settings) sees the write, not an earlier
  snapshot.
- `save_model_catalog_change(payload, *, profile_id=None)`: also writes the
  `app_settings` document directly (bypassing `update_settings()`), so it
  gets the same invalidation call on its success path.
- Confirmed via `grep` across the codebase that no other function writes
  the `app_settings` document (id `"app_settings"`) directly — every other
  `cosmos_settings_container` writer found (in `functions_app_maintenance.py`,
  `functions_shared_cache.py`, `functions_mcp_server_enterprise.py`,
  `functions_document_access_index.py`, `functions_documents.py`,
  `functions_data_management.py`, `background_tasks.py`) writes a different
  document id in the same shared "settings" Cosmos container. These two
  invalidation call sites are complete coverage.

### Why This Is Safe

- **Request-scoped, not process-wide.** `app_settings_cache.py`'s own module
  docstring states app settings must come from Redis or Cosmos, *never from
  a worker-local snapshot*, specifically so every worker sees an admin's
  change on its very next request. A long-lived, process-wide cache (like
  the credential-provider cache added in the same release) would violate
  that and reintroduce a real staleness risk across workers/instances. This
  cache instead lives on Flask's `g`, which Flask discards before the next
  request begins — it never persists across requests, workers, or
  processes, so there is no cross-request or cross-instance staleness,
  including in a multi-instance Azure Government cloud deployment.
- **Bypass paths are excluded.** Any caller that explicitly asks for a fresh
  Cosmos read (`use_cosmos=True`) or the settings source metadata
  (`include_source=True`) skips the cache entirely in both directions.
- **Invalidated on every known write path within the same request.** Both
  functions that can change the `app_settings` document call the
  invalidation helper on success, so a read-after-write within one request
  always sees the write.
- **Copies, not shared references.** Both the cached value and the value
  returned on a cache hit are independent deep copies (via
  `_clone_user_settings_doc`), so a caller mutating its returned dict cannot
  corrupt the cached entry or another caller's copy.
- **No behavior change for any caller.** `get_settings()`'s return shape,
  defaulting logic, and `include_source`/`use_cosmos` semantics are
  unchanged; only the normal, no-argument call path is deduped.

## Testing

New file: `functional_tests/test_app_settings_request_scoped_cache.py` (7
tests), exercising the real `functions_settings` module directly (not an
AST-extraction stub) against a fake in-memory store:

- `test_version_is_at_least_implementation_version`
- `test_repeat_calls_within_one_request_read_the_store_once`
- `test_a_new_request_reads_fresh`
- `test_use_cosmos_true_bypasses_and_does_not_populate_the_cache`
- `test_include_source_is_never_cached_or_served_from_cache`
- `test_returned_settings_are_independent_copies`
- `test_update_settings_invalidates_so_a_later_read_in_the_same_request_sees_it`

A regression was found and fixed during development: four independently
hand-maintained AST-extraction test harnesses elsewhere in the suite (each
extracts `get_settings`/`update_settings`/`save_model_catalog_change`'s
source out of the real file into an isolated namespace of stubs for fast,
dependency-free testing) did not know about the new helper calls, which
produced a `NameError` inside their sandboxed `exec`, silently swallowed by
each function's own broad `except Exception` and turned into an incorrect
`False`/`500` return rather than a visible crash:

- `test_app_settings_store_consistency.py` (`load_get_settings` and
  `load_update_settings`, also reused by `test_app_settings_store_plain_dict_reads.py`
  and `test_app_settings_embedding_write_guard.py`)
- `test_content_screening_settings_api.py` (`settings_functions`)
- `test_model_catalog_api.py`
- `test_workflow_orchestration_limits_settings.py` (`_settings_writer`, also
  reused by `test_chat_workflow_results_admin.py`,
  `test_orchestration_workflow_proposals_admin.py`, and
  `test_orchestration_workflow_runs_admin.py`)

All four were fixed by adding stubs for
`_get_request_cached_app_settings`/`_set_request_cached_app_settings`/
`_delete_request_cached_app_settings` to their respective namespaces.

Full regression run (per-file isolated): the 16 files that exercise
`functions_settings.py` via any of the above harnesses, plus the new test
file: 448 passed, 3 xfailed, 96 subtests passed, zero failures. A broader
sample of the full functional suite (154 files, plus ~10 additional spot
checks picked from the diff against a pre-change baseline) confirmed no
further regressions; every other failing file in that comparison reproduces
identically with or without this change (pre-existing/environmental:
missing optional dev dependencies, a Node.js version incompatibility in
TS-interop tests, a `.venv`-directory-walking bug in an unrelated AST-scan
test, a missing PowerShell dependency, and parallel-test-runner timing
variance).

## Impact

A chat turn that previously triggered 300+ redundant Cosmos reads of the
`app_settings` document now triggers at most one per request (plus any
explicit `use_cosmos=True` bypass reads, unchanged). No change to settings
content, defaulting, or cross-request/cross-worker consistency.

## Validation

- `functional_tests/test_app_settings_request_scoped_cache.py`: 7/7 passed.
- 16-file settings-harness regression suite: 448 passed, 0 failed.
- Broader functional-suite spot checks: no additional regressions found.
