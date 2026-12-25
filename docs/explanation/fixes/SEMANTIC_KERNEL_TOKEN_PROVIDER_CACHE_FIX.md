# Semantic Kernel Token Provider Cache Fix

## Overview

Caches the Azure credential/bearer-token-provider object built for a model
connection instead of constructing a brand-new one on every call, so a chat
turn that needs a token for Azure OpenAI/Azure AI Foundry no longer pays a
full credential-chain probe multiple times per turn.

**Version**: 1.0.316
**Dependencies**: `semantic_kernel_loader.py`

## Issue Description

Real-world timing data (from `[CHAT_TIMING]` log checkpoints and a live app
log) showed a single chat turn spending roughly 61 seconds between
`scope_resolved` and `pre_response_tracking_init` — the dominant chunk of
that turn's total latency. Grepping that window found **four separate, full
`DefaultAzureCredential` chain-probe cycles** within one turn:
`EnvironmentCredential` fails → `ManagedIdentityCredential` times out probing
IMDS → `SharedTokenCacheCredential` fails (no Linux keyring) →
`AzureCliCredential` succeeds by shelling out to the `az` CLI. A single
`az account get-access-token` call alone measured ~1.1s on the affected
machine; four full chains cost substantially more.

### Root Cause

`build_token_provider()` (a nested helper inside `resolve_agent_config()`,
`semantic_kernel_loader.py`) constructed a brand-new
`DefaultAzureCredential()` (or `ClientSecretCredential()` for
`service_principal` auth) on every single call, with no caching. It is
called from multiple sites in the file — once per model connection/auxiliary
completion need — so a single chat turn that needs several model
connections paid the full credential-chain probe cost once per connection,
every turn.

This is substantially a local-development artifact: in Azure,
`ManagedIdentityCredential` succeeds on the first probe (no IMDS timeout, no
CLI fallback), so the chain is short. Locally, with no IMDS endpoint and no
cached token, every call falls through the whole chain to the `az` CLI.
Still, even the fast path isn't free, so caching the resulting credential
object is worthwhile regardless of environment.

## Technical Details

### Files Modified

- `application/single_app/semantic_kernel_loader.py`

### Code Changes

- Added `import threading`.
- Added a module-level cache: `_token_provider_cache` (a `dict`) guarded by
  `_token_provider_cache_lock` (a `threading.Lock`), and a new
  `_cached_token_provider(auth_settings, scope, authority)` function.
- The cache key is `(cache_identity_key, authority, scope)`, where
  `cache_identity_key` is `(auth_type, tenant_id, client_id, client_secret,
  managed_identity_client_id)` — every security-relevant field of the
  configured connection, so two differently-configured connections can never
  collide and share a token provider.
- On a cache miss, builds the credential exactly as before (
  `ClientSecretCredential` for `service_principal`, otherwise
  `DefaultAzureCredential`), wraps it with `get_bearer_token_provider(...)`,
  and stores the result.
- On a cache hit, returns the previously-built provider directly — no new
  credential object, no new chain probe.
- **Rotation handling**: a rotated service-principal secret changes
  `cache_identity_key` (the secret is part of it), which is correct — it
  must be a cache miss, not reuse of a stale token. But that alone would
  leave the old secret's entry cached forever alongside the new one. To
  avoid that, a separate `rotation_fingerprint` — the same identity fields
  *excluding* the secret, but *including* `authority` and `scope` — is used
  to find and evict only entries that are "the same connection, different
  secret." Entries for a legitimately different `scope`/`authority` under
  the same identity (e.g. an `aoai` scope and a `foundry` scope under the
  same managed identity) are deliberately left alone — they're independent,
  valid, simultaneously-cached entries, not staleness.
- `build_token_provider()` itself now only resolves `authority`/`scope` and
  delegates to `_cached_token_provider(...)`; the inline credential
  construction it used to do was removed (confirmed via `grep` that no
  duplicate `ClientSecretCredential(`/`DefaultAzureCredential(` calls remain
  outside `_cached_token_provider`).

### Why This Is Safe

- The underlying technique — reuse an SDK credential object instead of
  rebuilding it per call — is Microsoft's own documented recommendation.
  Azure Identity SDK credentials are explicitly thread-safe and designed to
  be long-lived; `get_bearer_token_provider`'s own token-expiry/refresh
  handling is unchanged and still runs on every call, so this does not
  weaken token-expiry validation in any way.
- The cache key includes every field that distinguishes one configured
  connection from another, so no two different connections can ever share a
  cached token provider.
- Caching a `ClientSecretCredential` does keep its plaintext secret-holding
  object alive in memory for the life of the process rather than letting it
  be garbage-collected quickly after each call. This is a real but minor
  widening of an already-existing exposure window — the app already holds
  the same secret in its settings in memory for the process lifetime.
- A rotated secret is excluded from reuse by construction (it changes the
  cache key), and the old entry is explicitly evicted rather than left to
  accumulate.
- A live managed-identity client ID change (without a process restart) is
  not automatically detected beyond the cache-key change triggering a
  rebuild for the new identity's calls; this matches this codebase's
  existing precedent that some configuration changes require a restart to
  take effect.

### Testing

New file: `functional_tests/test_semantic_kernel_token_provider_cache.py`
(6 tests):

- `test_same_auth_configuration_is_cached_and_reused` — identical calls
  build the credential once.
- `test_different_scope_is_a_cache_miss`
- `test_different_managed_identity_is_a_cache_miss`
- `test_two_scopes_under_the_same_identity_both_stay_cached` — guards the
  eviction logic against over-matching on identity alone.
- `test_rotated_service_principal_secret_is_a_cache_miss_and_evicts_the_old_entry`
  — caught a real bug during development (see below).
- `test_version_is_at_least_implementation_version`

A bug caught during development: the first eviction implementation compared
the *full* identity tuple (including the secret) to find stale entries,
which could never match a rotated secret's entry (a different secret
produces a different identity tuple by definition), so old entries were
never evicted. Fixed by computing the `rotation_fingerprint` described
above, which excludes the secret but includes everything else needed to
avoid evicting unrelated scope/authority combinations.

Full regression run (per-file isolated, via `scripts/run_tests.py
functional --files-from ...`, matching this project's test-isolation
convention): `test_semantic_kernel_operation_consistency.py`,
`test_semantic_kernel_startup_without_request_context.py`,
`test_chat_semantic_kernel_return_contract.py`,
`test_agent_credential_owner_runtime.py`,
`test_agent_credential_recovery_links.py`,
`test_agent_credential_reentry.py`, `test_agent_credential_security.py`,
`test_agent_delegation_auth_handoff.py`,
`test_agent_delegation_runtime.py`,
`test_global_agent_action_load_resilience.py`, and the new test file — all
11 files passed with no regressions.

## Impact

Chat turns that need one or more model-connection tokens no longer pay a
full `DefaultAzureCredential`/`ClientSecretCredential` construction (and, in
environments without a fast managed-identity probe, a full failed-chain
probe) on every call — only on the first call for a given configuration.
The benefit is largest in local development (no IMDS endpoint, falls
through to the `az` CLI); it is expected to be smaller, but still
non-zero, when actually deployed to Azure.

## Validation

- `functional_tests/test_semantic_kernel_token_provider_cache.py`: 6/6
  passed.
- Full related regression suite (11 files, listed above): all passed, no
  regressions.
