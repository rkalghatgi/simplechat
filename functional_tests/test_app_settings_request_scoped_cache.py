#!/usr/bin/env python3
# test_app_settings_request_scoped_cache.py
"""
Functional test for the request-scoped app settings cache.
Version: 1.0.317
Implemented in: 1.0.317

Real traffic showed one chat turn calling get_settings() (and so reading the shared
app_settings document from Cosmos) over 300 times, because nothing dedupes the many
independent call sites that each ask for settings during a single request. This test
ensures get_settings() answers repeat calls within one request from a request-scoped
cache instead of the store, that a new request always reads fresh, that use_cosmos=True
and include_source=True are never served from or written to the cache, and that
update_settings() invalidates the cache so a later get_settings() call in the same
request sees its own write.
"""

import copy
import os
import sys

from flask import Flask


sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'application', 'single_app'))

from test_support.versioning import assert_app_version_at_least  # noqa: E402


IMPLEMENTED_IN_VERSION = "1.0.317"


class _FakeStore:
    """Counts reads; writes mutate the document in place like the real store."""

    def __init__(self, document):
        self.document = dict(document)
        self.reads = 0
        self.writes = 0

    def read(self, use_cosmos=False):
        self.reads += 1
        return copy.deepcopy(self.document)

    def write(self, transform, *, expected_etag=None, defaults=None, write_guard=None):
        self.writes += 1
        candidate = transform(copy.deepcopy(self.document))
        self.document = candidate
        return copy.deepcopy(self.document)


def _make_app():
    app = Flask(__name__)
    app.secret_key = 'test-secret'
    return app


def _install_fake_store(functions_settings, monkeypatch, document=None):
    store = _FakeStore(document or {
        'id': 'app_settings', '_etag': 'etag-1', 'enable_redis_cache': False,
    })
    monkeypatch.setattr(functions_settings, '_get_app_settings_store', lambda: store)
    return store


def test_version_is_at_least_implementation_version():
    """The app version includes this fix."""
    assert_app_version_at_least(IMPLEMENTED_IN_VERSION)


def test_repeat_calls_within_one_request_read_the_store_once(monkeypatch):
    """Real traffic showed 300+ get_settings() calls in a single chat turn."""
    import functions_settings

    store = _install_fake_store(functions_settings, monkeypatch)
    app = _make_app()

    with app.test_request_context('/'):
        first = functions_settings.get_settings()
        for _ in range(20):
            functions_settings.get_settings()

    assert store.reads == 1, "Repeat calls in one request must not re-read the store"
    assert first.get('id') == 'app_settings'


def test_a_new_request_reads_fresh(monkeypatch):
    """The cache must never outlive the request that populated it."""
    import functions_settings

    store = _install_fake_store(functions_settings, monkeypatch)
    app = _make_app()

    with app.test_request_context('/'):
        functions_settings.get_settings()
        functions_settings.get_settings()
    with app.test_request_context('/'):
        functions_settings.get_settings()
        functions_settings.get_settings()

    assert store.reads == 2, "Each new request must read the store exactly once"


def test_use_cosmos_true_bypasses_and_does_not_populate_the_cache(monkeypatch):
    """An explicit authoritative read must never be served from, or feed, the cache."""
    import functions_settings

    store = _install_fake_store(functions_settings, monkeypatch)
    app = _make_app()

    with app.test_request_context('/'):
        functions_settings.get_settings(use_cosmos=True)
        functions_settings.get_settings(use_cosmos=True)
        functions_settings.get_settings()

    assert store.reads == 3, "use_cosmos=True must always re-read, and not satisfy the plain call after it"


def test_include_source_is_never_cached_or_served_from_cache(monkeypatch):
    """include_source=True must bypass the cache in both directions."""
    import functions_settings

    store = _install_fake_store(functions_settings, monkeypatch)
    app = _make_app()

    with app.test_request_context('/'):
        functions_settings.get_settings()
        settings, source = functions_settings.get_settings(include_source=True)
        functions_settings.get_settings()

    assert store.reads == 2, "A plain call, include_source=True, then a plain call: 2 reads, not 3 or 1"
    assert source in ("shared", "cosmos_forced", "cosmos_default_created")


def test_returned_settings_are_independent_copies(monkeypatch):
    """A caller mutating its settings dict must not corrupt what later callers see."""
    import functions_settings

    _install_fake_store(functions_settings, monkeypatch)
    app = _make_app()

    with app.test_request_context('/'):
        first = functions_settings.get_settings()
        first['enable_redis_cache'] = 'mutated-by-caller'
        second = functions_settings.get_settings()

    assert second.get('enable_redis_cache') is False, "A cache hit must return an independent copy"


def test_update_settings_invalidates_so_a_later_read_in_the_same_request_sees_it(monkeypatch):
    """update_settings() must not leave a stale pre-write snapshot cached for this request."""
    import functions_settings

    store = _install_fake_store(functions_settings, monkeypatch)
    monkeypatch.setattr(functions_settings, 'guard_settings_write', lambda *a, **k: None, raising=False)
    app = _make_app()

    with app.test_request_context('/'):
        before = functions_settings.get_settings()
        assert before.get('some_toggle') is None

        ok = functions_settings.update_settings({'some_toggle': True})
        assert ok is True

        after = functions_settings.get_settings()

    assert after.get('some_toggle') is True, "A later get_settings() call must see this request's own write"


if __name__ == '__main__':
    import pytest

    sys.exit(pytest.main([__file__, '-v']))
