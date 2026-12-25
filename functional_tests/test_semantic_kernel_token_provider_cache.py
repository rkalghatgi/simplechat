#!/usr/bin/env python3
"""
Functional test for semantic kernel token provider caching.
Version: 1.0.316
Implemented in: 1.0.316

This test ensures that _cached_token_provider() in semantic_kernel_loader.py reuses
a credential/token provider for a given auth configuration instead of constructing a
fresh DefaultAzureCredential/ClientSecretCredential on every call. Building a fresh
credential per call forces a full credential-chain probe from scratch every time
(measured locally at multiple seconds per call, several times per chat turn) instead
of letting the SDK's normal cached-token reuse work, which only applies when the same
credential instance is reused across calls.

It also ensures the cache key is specific enough that two different configured
connections -- or a rotated secret -- never risk reusing another identity's token,
and that a rotated identity doesn't leave a stale entry cached indefinitely.
"""

import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app")
)

from test_support.versioning import assert_app_version_at_least

IMPLEMENTED_IN_VERSION = "1.0.316"


def _load_module():
    import semantic_kernel_loader as module
    return module


def _patch_credentials(monkeypatch, module):
    """Replace the real Azure SDK constructors with counting stubs."""
    calls = {"default": 0, "service_principal": 0, "bearer_provider": 0}

    class _FakeDefaultAzureCredential:
        def __init__(self, **kwargs):
            calls["default"] += 1
            self.kwargs = kwargs

    class _FakeClientSecretCredential:
        def __init__(self, **kwargs):
            calls["service_principal"] += 1
            self.kwargs = kwargs

    def _fake_get_bearer_token_provider(credential, scope):
        calls["bearer_provider"] += 1
        # Return a distinct object per call so identity comparisons are meaningful,
        # but keep a reference to what built it for assertions.
        provider = lambda: f"token-for-{scope}"  # noqa: E731 - test stub
        provider.credential = credential
        provider.scope = scope
        return provider

    monkeypatch.setattr(module, "DefaultAzureCredential", _FakeDefaultAzureCredential)
    monkeypatch.setattr(module, "ClientSecretCredential", _FakeClientSecretCredential)
    monkeypatch.setattr(module, "get_bearer_token_provider", _fake_get_bearer_token_provider)
    module._token_provider_cache.clear()
    return calls


def test_same_auth_configuration_is_cached_and_reused(monkeypatch):
    module = _load_module()
    calls = _patch_credentials(monkeypatch, module)

    auth_settings = {"type": "managed_identity", "managed_identity_client_id": "mi-1"}
    first = module._cached_token_provider(auth_settings, "scope-a", "authority-a")
    second = module._cached_token_provider(dict(auth_settings), "scope-a", "authority-a")

    assert first is second, "Expected the same cached token provider to be returned."
    assert calls["default"] == 1, "Expected DefaultAzureCredential to be built only once."
    assert calls["bearer_provider"] == 1, "Expected get_bearer_token_provider to be called only once."


def test_different_scope_is_a_cache_miss(monkeypatch):
    module = _load_module()
    calls = _patch_credentials(monkeypatch, module)

    auth_settings = {"type": "managed_identity", "managed_identity_client_id": "mi-1"}
    module._cached_token_provider(auth_settings, "scope-a", "authority-a")
    module._cached_token_provider(auth_settings, "scope-b", "authority-a")

    assert calls["default"] == 2, "A different scope must not reuse another scope's token provider."


def test_different_managed_identity_is_a_cache_miss(monkeypatch):
    module = _load_module()
    calls = _patch_credentials(monkeypatch, module)

    module._cached_token_provider(
        {"type": "managed_identity", "managed_identity_client_id": "mi-1"}, "scope-a", "authority-a"
    )
    module._cached_token_provider(
        {"type": "managed_identity", "managed_identity_client_id": "mi-2"}, "scope-a", "authority-a"
    )

    assert calls["default"] == 2, (
        "Two different managed identities must never share a cached token provider."
    )


def test_two_scopes_under_the_same_identity_both_stay_cached(monkeypatch):
    """A different scope (e.g. aoai vs. foundry) under the same identity is a
    distinct, valid, independently-cached entry -- not staleness to evict. This
    guards the eviction logic against over-matching on identity alone."""
    module = _load_module()
    calls = _patch_credentials(monkeypatch, module)

    auth_settings = {"type": "managed_identity", "managed_identity_client_id": "mi-1"}
    first = module._cached_token_provider(auth_settings, "scope-aoai", "authority-a")
    second = module._cached_token_provider(auth_settings, "scope-foundry", "authority-a")

    assert calls["default"] == 2, "Two different scopes must each build their own credential."

    # Both entries must still be present and independently retrievable afterward.
    assert module._cached_token_provider(auth_settings, "scope-aoai", "authority-a") is first
    assert module._cached_token_provider(auth_settings, "scope-foundry", "authority-a") is second
    assert calls["default"] == 2, "Re-fetching either scope afterward must still hit the cache."


def test_rotated_service_principal_secret_is_a_cache_miss_and_evicts_the_old_entry(monkeypatch):
    module = _load_module()
    calls = _patch_credentials(monkeypatch, module)

    base_auth = {
        "type": "service_principal",
        "tenant_id": "tenant-1",
        "client_id": "client-1",
    }
    module._cached_token_provider({**base_auth, "client_secret": "secret-old"}, "scope-a", "authority-a")
    module._cached_token_provider({**base_auth, "client_secret": "secret-new"}, "scope-a", "authority-a")

    assert calls["service_principal"] == 2, "A rotated secret must force a fresh credential."

    # The stale entry for the old secret must not be left cached indefinitely
    # alongside the new one -- only one entry should remain for this identity.
    identity_entries = [
        key for key in module._token_provider_cache
        if key[0][1:4] == ("tenant-1", "client-1", "secret-new")
    ]
    assert len(identity_entries) == 1

    stale_entries = [
        key for key in module._token_provider_cache
        if key[0][1:4] == ("tenant-1", "client-1", "secret-old")
    ]
    assert not stale_entries, "The old secret's cached entry should have been evicted."


def test_version_is_at_least_implementation_version():
    assert_app_version_at_least(IMPLEMENTED_IN_VERSION)


if __name__ == "__main__":
    print("Run with pytest: this file uses the monkeypatch fixture.")
    sys.exit(0)
