# Settings Migration Write-Back Storm Fix

Fixed/Implemented in version: **1.0.117**

Related configuration update: `application/single_app/config.py` increments
`VERSION` from `1.0.116` to `1.0.117`.

## Issue

`get_settings()` was re-attempting its one-time retired-key migration write-back
(stripping `hide_app_title` and `enable_mixed_source_manifest` from the stored
document) on effectively every call, instead of once. Each attempt issued an
extra Cosmos DB write on top of the read `get_settings()` already does, and
under concurrent load those writes collided with each other (observed as
repeated `412` precondition-failed conflicts and retries), adding latency across
the whole app: a single streaming chat response was observed calling
`get_settings()`, and therefore attempting this write, 67+ times.

The root cause of why the stored document kept showing the retired keys as
present on every independent read (rather than the migration write actually
sticking) is still not confirmed. Diagnostic logging (tagged `[SETTINGS_DIAG]`)
remains in place in `functions_settings.py` and `app_settings_store.py` to help
track that down; this fix addresses the performance impact of the symptom in
the meantime without depending on that root cause being known.

## Root cause

`get_settings()` normalizes the settings document in memory on every call
(`normalize_loaded_settings`). When the normalized result differs from what was
stored, it writes the normalized result back to Cosmos so the one-time
migration persists. That write-back had no rate limiting: if the stored
document keeps appearing "dirty" on every read — for whatever reason is causing
that — every single `get_settings()` call attempts its own write-back, with no
memory of a write that just happened moments (or microseconds) ago on another
thread.

## Fix

This is a throttle on the symptom, not a fix for the unconfirmed root cause.
Every caller still gets a fully normalized, correct settings dict in memory
regardless of whether the write-back runs — the throttle only limits how often
the self-heal write actually reaches Cosmos.

`AppSettingsStore` (`app_settings_store.py`) gained a new method,
`write_if_due(transform, *, cooldown_seconds=30.0, ...)`, which wraps the
existing `write()` with a per-instance, thread-safe cooldown: at most one write
attempt is allowed per `cooldown_seconds` window, across any number of
concurrent callers. A call that lands inside the window returns `None` instead
of attempting a write; a call that gets through behaves exactly like `write()`,
including propagating `SettingsUnavailableError`/`SettingsConflictError` on
failure.

`get_settings()` (`functions_settings.py`) now calls
`store.write_if_due(normalize_loaded_settings)` instead of calling `write()`
directly. When the write is skipped, the already-normalized in-memory result is
returned as before; when it runs, logging and error handling are unchanged from
the prior behavior.

This does **not** change what any setting means, how admin saves behave (those
still call `write()`/`update_settings()` directly, unaffected by this throttle),
or how often the stored document eventually loses the retired keys when the
write-back does run — it only caps how often the self-heal write is attempted
under load.

### Files modified

- `application/single_app/app_settings_store.py`: new `write_if_due()` method
  and per-instance cooldown state on `AppSettingsStore`.
- `application/single_app/functions_settings.py`: `get_settings()`'s migration
  write-back now calls `store.write_if_due(normalize_loaded_settings)` instead
  of `store.write(normalize_loaded_settings)`.
- `functional_tests/test_settings_migration_write_throttle.py`: new coverage for
  the throttle (first call always allowed, repeated calls inside the window
  skipped, re-arms after the window elapses, exactly one winner under
  concurrent callers, and a real write failure still propagates).
- `functional_tests/test_app_settings_cache_versioning.py`,
  `functional_tests/test_tabular_parity_stale_settings_migration.py`,
  `functional_tests/test_content_understanding_extraction_engine.py`: updated
  literal source-text contract checks that asserted the old
  `store.write(normalize_loaded_settings)` call site, to match the new
  `store.write_if_due(normalize_loaded_settings)` call site. The underlying
  contract each test enforces (the migration write stays wired into
  `get_settings()`'s merge flow) is unchanged.

### Behavior and impact

| Scenario | Before | After |
| --- | --- | --- |
| Stored document momentarily appears "dirty" on a single read | One Cosmos write attempt | One Cosmos write attempt (unchanged) |
| Stored document appears "dirty" on many `get_settings()` calls within a short window | One Cosmos write attempt per call | At most one Cosmos write attempt per 30-second window, process-wide |
| Concurrent threads detect "dirty" at the same time | Each attempts its own write, racing and retrying on conflicts | Exactly one attempts a write; the rest skip immediately |
| Settings value returned to any caller | Fully normalized | Fully normalized (unchanged) |
| Admin-initiated settings save | Calls `write()` directly, unaffected | Unchanged |
| A real write failure (e.g. a genuine Cosmos outage) during the allowed attempt | Raised to the caller | Still raised to the caller |

## Validation

- `functional_tests/test_settings_migration_write_throttle.py`: 5 new tests, all
  passing — first-call pass-through, cooldown-window skipping, re-arming after
  the cooldown elapses, exactly-one-winner under 20 concurrent threads, and
  write-failure propagation through the throttle.
- Re-ran the full existing settings/app-settings-store/cache/migration suite
  (`test_app_settings_store_consistency.py`,
  `test_app_settings_store_plain_dict_reads.py`,
  `test_app_settings_cache_versioning.py`,
  `test_custom_endpoint_settings_migration.py`,
  `test_tabular_parity_stale_settings_migration.py`,
  `test_cosmos_wave1_cache_fallback.py`,
  `test_app_settings_auxiliary_writers.py`,
  `test_app_settings_embedding_write_guard.py`,
  `test_content_understanding_extraction_engine.py`,
  `test_yamcs_tls_verify.py`): **228 passed**, 0 failed, after updating the
  three literal source-text contract assertions noted above.
- Not yet verified: a live reproduction confirming the Cosmos write/retry
  volume actually drops under the original repro conditions (a single
  streaming chat response previously triggering 67+ migration write attempts).
  The `[SETTINGS_DIAG]` diagnostic logging left in place from the earlier
  investigation will show this directly on the next reproduction.

## Known follow-up

The root cause of why the stored document keeps showing the retired keys as
present — rather than the one-time migration actually sticking — is still
unconfirmed. The `[SETTINGS_DIAG]` logging in `functions_settings.py` (the
pre/post-write diff and outcome) and `app_settings_store.py` (a stack trace the
instant any write candidate still contains `hide_app_title` or
`enable_mixed_source_manifest`) remains in place to catch it on a future
reproduction. Once the cause is confirmed, this logging should be removed and,
depending on what is found, this throttle may become unnecessary (if the
re-introduction is itself fixed) or may be worth keeping as defense in depth.
