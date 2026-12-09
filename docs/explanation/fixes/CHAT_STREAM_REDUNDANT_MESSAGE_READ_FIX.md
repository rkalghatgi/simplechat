# Chat Stream Redundant User-Message Re-Read Fix

Fixed/Implemented in version: **1.0.118**

Related configuration update: `application/single_app/config.py` increments
`VERSION` from `1.0.117` to `1.0.118`.

## Issue

Investigating the delay users see between the "Thinking" placeholder appearing
and the first real reasoning step (`thought` SSE event) in `/api/chat/stream`
found a chain of ~8-10 sequential, synchronous Cosmos DB round trips in the
common (no RAG, no prior context) path before any model call is made: attempt
admission, save the user message, log chat activity, update the conversation
title/last-updated timestamp, and — the target of this fix — a re-read of the
user message document that was just written (or, for a retry/edit, just
loaded) moments earlier in that same request.

That re-read happens inside `_initialize_assistant_response_tracking()`, a
helper shared by four call sites, via `_load_user_message_response_context()`,
which does a `cosmos_messages_container.read_item(...)` purely to recover
`user_info`, `thread_id`, and `previous_thread_id` for the assistant message
about to be created.

## Root cause

At the `/api/chat/stream` call site specifically (unlike the other three call
sites of this shared helper), those three values are already held in local
variables with no possibility of having diverged from Cosmos by the time
`_initialize_assistant_response_tracking()` runs:

- New-message path: `user_metadata` was just constructed and the user message
  document containing it was just written in this same request.
- Retry/edit path: the same values were already loaded earlier in this same
  request to build the retry/edit branch's `user_metadata`/`user_message_doc`.

The Cosmos `read_item()` call was therefore pure overhead at this one call
site — guaranteed to return exactly what the caller already had in memory,
just slower.

## Fix

`_initialize_assistant_response_tracking()` (`route_backend_chats.py`) gained
an optional `known_response_context` parameter. When supplied, it is used
directly as the function's `response_message_context` return value instead of
calling `_load_user_message_response_context()`. When omitted (the default),
behavior is completely unchanged — it still performs the Cosmos read exactly
as before.

Only the `/api/chat/stream` call site passes `known_response_context`, built
from the values it already has locally:

```python
known_response_context={
    'user_info': user_metadata.get('user_info'),
    'thread_id': current_user_thread_id,
    'previous_thread_id': previous_thread_id,
}
```

The other three call sites of `_initialize_assistant_response_tracking()` are
unchanged and continue to perform the Cosmos read, since this fix only
addresses the one call site where the extra read was provably redundant.

### Files modified

- `application/single_app/route_backend_chats.py`:
  `_initialize_assistant_response_tracking()` gained the optional
  `known_response_context` parameter; the `/api/chat/stream` call site now
  supplies it.
- `functional_tests/test_chat_stream_response_tracking_skips_redundant_read.py`:
  new coverage — a supplied `known_response_context` is used verbatim and
  `_load_user_message_response_context()` is never called; the default
  (no `known_response_context`) path still calls it exactly once; and a
  literal source-text check confirming the streaming call site actually wires
  `known_response_context` through.

### Behavior and impact

| Scenario | Before | After |
| --- | --- | --- |
| `/api/chat/stream`, new message | Cosmos `read_item()` re-read of the just-saved user message | No re-read; values reused from the local request state |
| `/api/chat/stream`, retry/edit | Cosmos `read_item()` re-read of the just-loaded user message | No re-read; values reused from the local request state |
| Other 3 call sites of `_initialize_assistant_response_tracking()` | Cosmos `read_item()` read | Unchanged — still reads |
| `response_message_context` values returned | Correct | Identical values, just sourced from memory instead of Cosmos |

This removes one synchronous Cosmos round trip from the pre-first-thought
critical path of every streamed chat response. It does not address the other
Cosmos round trips identified in the same investigation (attempt admission,
message save, activity logging, title/last-updated update) — those remain
synchronous and were explicitly out of scope for this change; batching or
Redis-backing them would require new development work (confirmed via `grep`
that neither `ChatAttemptStore` nor `log_chat_activity` has any Redis code
path today).

## Validation

- `functional_tests/test_chat_stream_response_tracking_skips_redundant_read.py`:
  4 new tests, all passing — `known_response_context` bypasses the Cosmos
  read entirely, the default path still performs exactly one read, the
  streaming call site's source wires `known_response_context` through, and
  the app version reflects this fix.
- Re-ran a targeted 9-file, 140-test regression suite covering chat retry,
  edit, streaming parity, thought-tracker init, content-safety thread
  alignment, image chat routes, message metadata loading, workflow result
  chat routes, and analyze backend integration: **140 passed**, 1 xfailed
  (pre-existing, unrelated), 0 failed.
- Not yet verified: a live, subjective before/after comparison of the
  thinking-to-first-thought gap — this fix removes one round trip out of
  several in that chain, so any perceptible difference is expected to be
  partial, not a full elimination of the delay.
