# Chat Grounded History Preflight Dedup Fix

## Overview

Removes a duplicate Cosmos DB conversation fetch and a duplicate "summarize
older history" Azure OpenAI completion call that both ran, back-to-back, on
every grounded follow-up chat turn.

**Version**: 1.0.314
**Dependencies**: `route_backend_chats.py`

## Issue Description

On a chat turn that follows up on prior grounded documents (i.e. one with
`prior_grounded_document_refs`), the route runs a "preflight" step to decide
whether the existing conversation context alone can answer the question
before doing any new document retrieval. That preflight step:

1. Fetches the entire conversation's messages from Cosmos DB
   (`SELECT * FROM c WHERE c.conversation_id = @conv_id ORDER BY c.timestamp ASC`).
2. Calls `build_conversation_history_segments(...)`, which — when
   `enable_summarize_content_history_beyond_conversation_history_limit` is
   on — makes its own Azure OpenAI completion call to summarize older
   messages.
3. Uses that history to run `assess_history_only_answerability()`.

A few hundred lines later, the route's "FINAL history preparation" step,
which actually builds the conversation history sent to the model, **re-ran
the exact same two steps**: it re-fetched the entire conversation with an
identical query, and called `build_conversation_history_segments(...)` again
with the same inputs — which, when summarization was enabled, re-ran the
same "summarize older history" completion call a second time, discarding the
first result. `log_history_summary_usage()` was also called twice,
double-counting the history-summary token usage for the turn.

This duplication happened identically in both the non-streaming and
streaming chat code paths.

### Root Cause

The FINAL history preparation step had no way of knowing the preflight step
had already computed the same result moments earlier in the same request,
so it unconditionally redid the work from scratch.

## Technical Details

### Files Modified

- `application/single_app/route_backend_chats.py`

### Code Changes

- Added `reusable_preflight_all_messages` and
  `reusable_preflight_history_segments`, initialized to `None` immediately
  before each preflight block (one in the non-streaming path, one in the
  streaming path).
- When the preflight block successfully fetches messages and builds history
  segments, it now also stashes them in these two variables.
- The FINAL history preparation step (in both code paths) now checks
  whether a reusable preflight result is available; if so, it uses it
  directly instead of re-querying Cosmos and re-running
  `build_conversation_history_segments(...)` (and, by extension,
  `log_history_summary_usage(...)`).
- When there's nothing to reuse — no prior grounded document refs, or the
  preflight block raised before completing — the original fetch-and-build
  logic still runs unchanged, inside an `else` branch. No existing fallback
  behavior was removed.

### Why This Is Safe

The FINAL step's `include_assistant_citation_context` argument is derived
from `not explicit_external_retrieval_requested and not
mixed_source_explicit_selection`. The preflight block only runs when both of
those flags are already `False` (they gate the preflight block's own outer
`if`), so whenever a reusable result exists, the FINAL step's computed value
for that argument is always `True` — matching the preflight call's default.
None of `conversation_history_limit`,
`enable_summarize_content_history_beyond_conversation_history_limit`,
`gpt_client`, `gpt_model`, `gpt_reasoning_model_name`, `user_message_id`, or
`user_message` are reassigned between the preflight block and the FINAL
step, and no message is written to the conversation in between — so the two
calls are guaranteed to have operated on identical inputs and would have
produced identical output.

### Testing

New test file: `functional_tests/test_chat_grounded_history_preflight_dedup.py`
(4 tests, literal-source-text contract style):

- `test_preflight_blocks_capture_reusable_history_segments` — confirms both
  preflight blocks (streaming and non-streaming) stash their result for
  reuse.
- `test_final_history_prep_reuses_preflight_result_instead_of_refetching` —
  confirms both FINAL history preparation blocks check for and use a
  reusable preflight result.
- `test_fallback_path_is_preserved_for_non_grounded_turns` — confirms the
  original fetch-and-build fallback is still present for turns that have
  nothing to reuse.
- `test_version_is_at_least_implementation_version` — version gate.

Full regression run across the related grounded-history, mixed-source, and
chat-route test files (`test_chat_history_grounded_follow_up_fix.py`,
`test_chat_stream_history_context_fix.py`,
`test_mixed_mode_history_and_memory_supersede_fix.py`,
`test_mixed_source_chat_search_consistency.py`,
`test_mixed_source_conversation_continuity.py`,
`test_mixed_source_hardening.py`,
`test_fact_memory_history_context_leak_fix.py`,
`test_image_chat_route_integration.py`,
`test_chat_route_unreachable_code_cleanup.py`,
`test_mixed_source_manifest_contracts.py`,
`test_mixed_source_settings_derivation.py`,
`test_mixed_source_analyze_workflow.py`,
`test_mixed_source_deferred_composition_phase5.py`) — all passed, no
regressions.

### Impact

- Grounded follow-up chat turns now make one Cosmos round trip for the
  conversation's messages instead of two, and — when
  `enable_summarize_content_history_beyond_conversation_history_limit` is
  on — one "summarize older history" completion call instead of two.
- `log_history_summary_usage()` is no longer double-counted for these
  turns.
- No behavior change for non-grounded turns, or for grounded turns where
  the preflight block doesn't run or fails before completing — those still
  use the original fetch-and-build path.

## Validation

- All 4 new tests pass.
- Full related regression suite (19+33 tests across 13 files) passes with
  no regressions.
