# test_settings_migration_write_throttle.py
"""
Functional test for the settings self-heal write-back throttle.
Version: 1.0.117
Implemented in: 1.0.117

Diagnosis (see docs/explanation/fixes/SETTINGS_MIGRATION_WRITE_STORM_FIX.md) found that
get_settings() re-ran its retired-key migration write-back on effectively every call once
the stored document carried any retired key, driving large amounts of avoidable Cosmos
write/retry traffic under load. This test ensures AppSettingsStore.write_if_due() allows at
most one write attempt per cooldown window across any number of callers/threads, never
blocks the very first attempt, re-arms once the window elapses, and still propagates a
real write failure to the caller exactly as write() does.
"""

import copy
import os
import sys
import threading

repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.append(repo_root)
sys.path.append(os.path.join(repo_root, "application", "single_app"))

from azure.core import MatchConditions
from azure.cosmos.exceptions import CosmosAccessConditionFailedError, CosmosResourceNotFoundError
from azure.cosmos._cosmos_responses import CosmosDict

from application.single_app.app_settings_store import AppSettingsStore, SettingsConflictError


class FakeCosmos:
    """Minimal single-document Cosmos double, mirroring the project's existing pattern."""

    def __init__(self, document=None):
        self.etag = 1
        self.document = document or {"id": "app_settings", "_etag": "1", "hide_app_title": False}
        self.writes = 0

    def _response(self, response_hook=None):
        document = CosmosDict(copy.deepcopy(self.document), response_headers={})
        if response_hook:
            response_hook({"x-ms-session-token": f"token-{self.etag}"}, document)
        return document

    def read_item(self, item, partition_key, *, response_hook=None, session_token=None):
        assert item == partition_key == "app_settings"
        if self.document is None:
            raise CosmosResourceNotFoundError(status_code=404, message="Missing")
        return self._response(response_hook)

    def replace_item(self, item, body, *, etag, match_condition, response_hook=None, session_token=None):
        assert match_condition == MatchConditions.IfNotModified
        if self.document["_etag"] != etag:
            raise CosmosAccessConditionFailedError(status_code=412, message="Conflict")
        self.etag += 1
        self.writes += 1
        self.document = {**copy.deepcopy(body), "_etag": str(self.etag)}
        return self._response(response_hook)


def _strip_hide_app_title(document):
    document = dict(document)
    document.pop("hide_app_title", None)
    return document


def test_first_call_is_always_due_and_writes():
    """The very first write-back attempt on a fresh store must not be throttled."""
    print("🔍 Validating the first self-heal write attempt is allowed...")
    cosmos = FakeCosmos()
    store = AppSettingsStore(cosmos)

    result = store.write_if_due(_strip_hide_app_title)

    assert result is not None
    assert "hide_app_title" not in result
    assert cosmos.writes == 1

    print("✅ First call wrote through.")


def test_subsequent_calls_within_cooldown_are_skipped():
    """Calls that land inside the cooldown window must not trigger another Cosmos write."""
    print("🔍 Validating calls inside the cooldown window are throttled...")
    cosmos = FakeCosmos()
    store = AppSettingsStore(cosmos)

    first = store.write_if_due(_strip_hide_app_title, cooldown_seconds=30.0)
    assert first is not None
    assert cosmos.writes == 1

    for _ in range(25):
        skipped = store.write_if_due(_strip_hide_app_title, cooldown_seconds=30.0)
        assert skipped is None

    assert cosmos.writes == 1, "no additional Cosmos writes should happen inside the cooldown window"

    print("✅ Repeated calls inside the cooldown window were throttled; one Cosmos write total.")


def test_call_is_due_again_after_cooldown_elapses(monkeypatch):
    """Once the cooldown window has passed, a write attempt is allowed again."""
    print("🔍 Validating the throttle re-arms after its cooldown window...")
    import application.single_app.app_settings_store as store_module

    now = [1000.0]
    monkeypatch.setattr(store_module.time, "time", lambda: now[0])

    cosmos = FakeCosmos()
    store = AppSettingsStore(cosmos)

    assert store.write_if_due(_strip_hide_app_title, cooldown_seconds=30.0) is not None
    assert store.write_if_due(_strip_hide_app_title, cooldown_seconds=30.0) is None
    assert cosmos.writes == 1

    now[0] += 31.0

    second = store.write_if_due(_strip_hide_app_title, cooldown_seconds=30.0)
    assert second is not None
    assert cosmos.writes == 2

    print("✅ Throttle re-armed after the cooldown window elapsed.")


def test_only_one_writer_wins_under_concurrent_callers():
    """Many threads racing the gate at once must still produce exactly one Cosmos write."""
    print("🔍 Validating only one concurrent caller reaches Cosmos...")
    cosmos = FakeCosmos()
    store = AppSettingsStore(cosmos)

    results = []
    results_lock = threading.Lock()
    start_barrier = threading.Barrier(20)

    def worker():
        start_barrier.wait()
        outcome = store.write_if_due(_strip_hide_app_title, cooldown_seconds=30.0)
        with results_lock:
            results.append(outcome)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    non_skipped = [r for r in results if r is not None]
    assert len(non_skipped) == 1, f"expected exactly one winner, got {len(non_skipped)}"
    assert cosmos.writes == 1

    print("✅ Exactly one of 20 concurrent callers reached Cosmos.")


def test_write_failure_still_propagates_through_the_throttle():
    """A real write failure on the attempt that gets through must still raise, not be hidden."""
    print("🔍 Validating a write failure during the allowed attempt still raises...")
    cosmos = FakeCosmos()
    store = AppSettingsStore(cosmos)

    try:
        store.write_if_due(_strip_hide_app_title, expected_etag="not-the-real-etag")
        raised = False
    except SettingsConflictError:
        raised = True

    assert raised, "a stale expected_etag must still surface as a conflict, not be swallowed"
    assert cosmos.writes == 0

    print("✅ Write failures still propagate through the throttle.")


def run_tests():
    tests = [
        test_first_call_is_always_due_and_writes,
        test_subsequent_calls_within_cooldown_are_skipped,
        test_only_one_writer_wins_under_concurrent_callers,
        test_write_failure_still_propagates_through_the_throttle,
    ]
    results = []

    for test in tests:
        print(f"\n🧪 Running {test.__name__}...")
        try:
            test()
            print("✅ Test passed")
            results.append(True)
        except Exception as exc:
            print(f"❌ Test failed: {exc}")
            import traceback

            traceback.print_exc()
            results.append(False)

    success = all(results)
    print(f"\n📊 Results: {sum(results)}/{len(results)} tests passed")
    return success


if __name__ == "__main__":
    success = run_tests()
    sys.exit(0 if success else 1)
