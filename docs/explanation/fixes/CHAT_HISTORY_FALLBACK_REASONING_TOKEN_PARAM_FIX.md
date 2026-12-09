# History-Only Answerability Fast Path Silently Disabled for Reasoning Models

Fixed/Implemented in version: **1.0.119**

Related configuration update: `application/single_app/config.py` increments
`VERSION` from `1.0.118` to `1.0.119`.

## Issue

While investigating the "thinking" delay before the first chat reasoning step,
log analysis of a live `/api/chat/stream` request (`doc_scope=all`, a group
workspace with 9 accessible document sources) showed a `[MIXED_SOURCE_MANIFEST]`
document-source resolution step taking **15.7–17.5 seconds** by itself.

The same request's log also showed:

```
[STREAMING][History Fallback] History-only sufficiency assessment failed:
Error code: 400 - {'error': {'message': "Unsupported parameter: 'max_tokens'
is not supported with this model. Use 'max_completion_tokens' instead.", ...
'code': 'unsupported_parameter'}}
```

## Root cause

`assess_history_only_answerability()` (`route_backend_chats.py`) is a fast-path
check: when the conversation already has enough grounded context to answer the
new question, it lets the response skip the full, multi-second document-manifest
resolution shown above. It unconditionally called the model with
`max_tokens=180, temperature=0`.

Reasoning models (the `gpt-5`/`o1`/`o3`/`o4` family — which includes `gpt-5.1`,
the model in the reproduction above) reject `max_tokens` outright over the API
and require `max_completion_tokens` instead; they also only accept their
default `temperature`. The resulting `BadRequestError` was caught by the
caller and only `debug_print`-logged, not surfaced — so this fast path has
been silently non-functional for any reasoning model since it was written:
every message for those models fell through to the full document-manifest
resolution shown in the log, even when the answer was already in the
conversation history.

## Fix

`assess_history_only_answerability()` now detects a reasoning model using the
exact same name-prefix heuristic this file already uses a few hundred lines
below it, for the analogous older-history summary call
(`build_conversation_history_segments()`'s `is_reasoning_summary_model` check):
a model name starting with, or containing `-`, one of `gpt-5`, `o1`, `o3`,
`o4`.

- Reasoning models now receive `max_completion_tokens=180` and no
  `temperature` argument.
- Every other model keeps the exact original call: `max_tokens=180,
  temperature=0`.

Both call sites of `assess_history_only_answerability()` (the non-streaming
chat route and `/api/chat/stream`) are fixed automatically, since both call the
same shared function.

This does not change the manifest-resolution path itself, and does not
guarantee the fast path will now succeed (the model may still determine the
history is insufficient) — it only lets the attempt actually reach the model
instead of failing before it does.

### Files modified

- `application/single_app/route_backend_chats.py`:
  `assess_history_only_answerability()` now branches on a reasoning-model
  check before choosing which token-limit parameter (and whether a
  `temperature`) to send.
- `functional_tests/test_chat_history_fallback_reasoning_token_param_fix.py`:
  new coverage — a literal source-text contract test (consistent with this
  file's existing testing convention) confirming the reasoning branch sends
  only `max_completion_tokens`, the non-reasoning branch is byte-for-byte
  unchanged (`max_tokens=180, temperature=0`), and the detection heuristic
  matches the pre-existing one used elsewhere in this file.

### Behavior and impact

| Scenario | Before | After |
| --- | --- | --- |
| Reasoning model (`gpt-5.1`, `o1`, `o3`, `o4`, etc.) | Assessment call always raised `BadRequestError`, swallowed; fast path never engaged | Assessment call reaches the model; fast path can engage when history is sufficient |
| Non-reasoning model | `max_tokens=180, temperature=0` | Unchanged |
| When the model decides history is insufficient | Falls through to full document-manifest resolution | Unchanged — falls through the same way |
| Non-streaming chat route | Same bug, same fix | Same bug, same fix (shared function) |

## Validation

- `functional_tests/test_chat_history_fallback_reasoning_token_param_fix.py`:
  4 new tests, all passing.
- Re-ran a 10-file targeted regression suite (chat retry lifecycle, retry/edit
  streaming parity, thought-tracker init, content-safety thread alignment,
  image chat routes, message metadata loading, workflow result chat routes,
  analyze backend integration, plus the two most recent fixes' own tests):
  all passing, 0 failed.
- Not yet verified: a live reproduction confirming the fast path actually
  engages for a `gpt-5.1` conversation where history is sufficient, and that
  the 15–17s manifest-resolution cost is avoided in that case. The
  conversation used in the original reproduction did not have sufficient
  grounded history for this specific question, so the model may legitimately
  still choose to search; this fix only restores the fast path's ability to
  be considered at all.
