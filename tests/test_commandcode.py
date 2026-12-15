from __future__ import annotations

from pathlib import Path

from plugin.commandcode import (
    ENDPOINTS,
    QuotaSnapshotStore,
    TransportError,
    key_fingerprint,
)

from .conftest import FakeTransport, default_responses


def _store(storage: Path, transport: FakeTransport, *, now: float = 1_770_000_000.0) -> QuotaSnapshotStore:
    return QuotaSnapshotStore(
        storage,
        base_url="https://mock.invalid",
        timeout_seconds=5,
        transport=transport,
        now=lambda: now,
    )


def test_refresh_reads_all_four_endpoints_in_parallel_and_keeps_their_shapes(storage):
    transport = FakeTransport(default_responses())
    store = _store(storage, transport)
    store.configure("fixture-key")

    store.refresh(force=True)

    snapshot = store.snapshot()
    assert snapshot.value("credits")["credits"]["monthlyCredits"] == 12.0
    assert snapshot.value("usage")["totalMonthlyCredits"] == 38.0
    assert snapshot.value("subscriptions")["status"] == "active"
    assert snapshot.value("whoami")["name"] == "测试账号"
    assert len(transport.calls) == 4
    assert {call["path"] for call in transport.calls} == {endpoint.path for endpoint in ENDPOINTS}
    assert all(call["headers"]["authorization"] == "Bearer fixture-key" for call in transport.calls)
    # The key itself never becomes part of the snapshot.
    assert "fixture-key" not in str(snapshot.as_dict())


def test_a_401_is_never_masked_by_cached_data(storage):
    transport = FakeTransport(default_responses())
    store = _store(storage, transport)
    store.configure("fixture-key")
    store.refresh(force=True)
    assert store.snapshot().value("credits") is not None

    transport.responses = {path: (401, {}) for path in transport.responses}
    store.refresh(force=True)

    snapshot = store.snapshot()
    assert snapshot.value("credits") is None, "a refused key must not keep showing the old balance"
    assert "401" in snapshot.errors["credits"]
    assert snapshot.value("usage") is None


def test_a_transient_failure_falls_back_to_the_last_good_value(storage):
    transport = FakeTransport(default_responses())
    store = _store(storage, transport)
    store.configure("fixture-key")
    store.refresh(force=True)

    transport.responses["/alpha/billing/credits"] = (503, {})
    store.refresh(force=True)

    snapshot = store.snapshot()
    assert snapshot.value("credits")["credits"]["monthlyCredits"] == 12.0
    assert "HTTP 503" in snapshot.errors["credits"]


def test_a_value_older_than_six_hours_is_dropped_on_failure(storage):
    transport = FakeTransport(default_responses())
    clock = [1_770_000_000.0]
    store = QuotaSnapshotStore(
        storage, base_url="https://mock.invalid", transport=transport, now=lambda: clock[0]
    )
    store.configure("fixture-key")
    store.refresh(force=True)

    clock[0] += 7 * 60 * 60
    transport.responses["/alpha/billing/credits"] = (500, {})
    store.refresh(force=True)

    assert store.snapshot().value("credits") is None


def test_a_connection_error_is_retried_once_but_a_timeout_is_not(storage):
    transport = FakeTransport(default_responses())
    store = _store(storage, transport)
    store.configure("fixture-key")

    transport.fail("/alpha/billing/credits", TransportError("ConnectionResetError: reset"))
    store.refresh(force=True)
    assert store.snapshot().value("credits") is not None, "the retry should have succeeded"
    assert len(transport.calls_for("/alpha/billing/credits")) == 2

    calls_before = len(transport.calls_for("/alpha/billing/credits"))
    transport.fail("/alpha/billing/credits", TransportError("请求超时（5s）", timed_out=True))
    store.refresh(force=True)
    assert len(transport.calls_for("/alpha/billing/credits")) == calls_before + 1, (
        "a deliberate timeout must not be retried"
    )
    assert "超时" in store.snapshot().errors["credits"]


def test_the_snapshot_survives_a_restart_only_for_the_same_key(storage):
    transport = FakeTransport(default_responses())
    first = _store(storage, transport)
    first.configure("fixture-key")
    first.refresh(force=True)

    online = FakeTransport({})  # nothing is reachable after the restart
    restarted = _store(storage, online)
    restarted.configure("fixture-key")
    assert restarted.snapshot().value("credits")["credits"]["monthlyCredits"] == 12.0

    other_key = _store(storage, online)
    other_key.configure("another-key")
    assert other_key.snapshot().value("credits") is None, "a different key must not reuse the snapshot"
    assert key_fingerprint("fixture-key") != key_fingerprint("another-key")


def test_refresh_without_a_key_does_nothing(storage):
    transport = FakeTransport(default_responses())
    store = _store(storage, transport)
    assert store.request_refresh() is False
    store.refresh(force=True)
    assert transport.calls == []
    assert store.snapshot().fingerprint == ""


def test_a_refresh_is_only_due_once_its_endpoint_ttl_expired(storage):
    transport = FakeTransport(default_responses())
    clock = [1_770_000_000.0]
    store = QuotaSnapshotStore(
        storage, base_url="https://mock.invalid", transport=transport, now=lambda: clock[0]
    )
    store.configure("fixture-key")
    store.refresh(force=True)
    assert {endpoint.key for endpoint in store.due()} == set()

    clock[0] += 3 * 60  # three minutes: only the cheap balance call is due again
    assert [endpoint.key for endpoint in store.due()] == ["credits"]

    clock[0] += 30 * 60
    assert {endpoint.key for endpoint in store.due()} == {"credits", "usage", "subscriptions", "whoami"}
