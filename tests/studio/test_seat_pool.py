import json
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

import pytest

from omnigent.stores.studio_tasks import StudioTaskStore
from omnigent.studio import rpc
from omnigent.studio.seat_pool import PoolExhausted, SeatPool, SeatQuota


def test_pool_balances_concurrent_reservations_and_retries_only_quota(db_uri):
    tasks = StudioTaskStore(db_uri)
    for slot, weight in [("one", 1), ("two", 2)]:
        tasks.admin_seat(
            "admin",
            rpc.Seat(
                slot_id=slot,
                harness="codex-native",
                encrypted_profile_ref=slot,
                enabled=True,
                weight=weight,
            ),
        )
    pool = SeatPool(db_uri)
    with ThreadPoolExecutor(max_workers=3) as workers:
        slots = list(workers.map(lambda _: pool.reserve("codex-native").slot_id, range(3)))
    assert sorted(slots) == ["one", "two", "two"]
    attempts = []

    def admit(seat):
        attempts.append(seat.slot_id)
        if len(attempts) == 1:
            raise SeatQuota(retry_after=60)
        return seat.slot_id

    start = monotonic()
    assert pool.dispatch("codex-native", admit) == attempts[-1]
    assert len(set(attempts)) == 2 and monotonic() - start < 10
    assert pool.reserve("codex-native").slot_id == attempts[-1]
    with pytest.raises(PoolExhausted):
        pool.reserve("claude-native")


def test_seat_fallback_uses_operator_provider_and_preserves_reference(db_uri, monkeypatch):
    import json
    from uuid import uuid4

    import httpx
    from fastapi import HTTPException

    from omnigent.db.db_models import workspace_scope

    tasks = StudioTaskStore(db_uri, clock=lambda: 1000000)
    pool = SeatPool(db_uri, clock=tasks.clock)
    base = {"slot_id": "primary", "harness": "claude-native", "enabled": True}
    ref = uuid4().hex
    tasks.admin_seat("operator", rpc.Seat(**base, encrypted_profile_ref=ref, weight=4))
    switch = rpc.Seat(**base, routing_mode="fallback")
    with pytest.raises(HTTPException, match="No fallback"):
        tasks.admin_seat("operator", switch)
    monkeypatch.setenv("OMNIGENT_STUDIO_LOCAL_FALLBACK", "1")
    assert tasks.admin_seat("operator", switch)["weight"] == 4
    modes = []

    def admit(request):
        body = json.loads(request.content)
        modes.append(body["mode"])
        if body["mode"] == "on_prem":
            assert "reference" not in body
            return httpx.Response(200, json={"profile": "local", "provider": "sparkle"})
        assert body["reference"] == ref
        return httpx.Response(200, json={"profile": "work"})

    with httpx.Client(transport=httpx.MockTransport(admit)) as client:
        assert pool.launch_profile("claude-native", uuid4().hex, client) == "local"
        tasks.admin_seat("operator", rpc.Seat(**base, routing_mode="subscription"))
        assert pool.launch_profile("claude-native", uuid4().hex, client) == "work"
        tasks.admin_seat("operator", rpc.Seat(**{**base, "enabled": False}))
        assert pool.launch_profile("claude-native", uuid4().hex, client) == "local"
        assert modes == ["on_prem", "subscription", "on_prem"]
    assert tasks.inventory("operator", rpc.Page(), True)["seats"][0]["usage_7d"] == 2
    assert "usage_7d" not in tasks.inventory("operator", rpc.Page())["seats"][0]
    with workspace_scope(45):
        assert tasks.inventory("operator", rpc.Page(), True)["seats"] == []
    tasks.clock = lambda: 2000000
    assert tasks.inventory("operator", rpc.Page(), True)["seats"][0]["usage_7d"] == 0


def test_assigned_seats_only_balance_within_owner_grants(db_uri, monkeypatch, tmp_path):
    import httpx

    from omnigent.db.db_models import current_workspace_id, workspace_scope
    from omnigent.studio.seat_pool import assigned_slots

    policy = tmp_path / "assignments.json"
    org = current_workspace_id()
    policy.write_text(json.dumps({str(org): {"alice": ["personal", "shared"], "bob": ["shared"]}}))
    monkeypatch.setenv("OMNIGENT_STUDIO_SEAT_ASSIGNMENTS", str(policy))
    tasks = StudioTaskStore(db_uri)
    for slot in ("personal", "shared"):
        tasks.admin_seat(
            "admin",
            rpc.Seat(
                slot_id=slot, harness="codex-native", encrypted_profile_ref=slot, enabled=True
            ),
        )
    alice = SeatPool(db_uri, allowed_slots=assigned_slots("alice"))
    assert {alice.reserve("codex-native").slot_id for _ in range(2)} == {"personal", "shared"}
    bob = SeatPool(db_uri, allowed_slots=assigned_slots("bob"))
    with pytest.raises(PoolExhausted):
        bob.dispatch("codex-native", lambda _: reject_quota())
    assert assigned_slots(None) == assigned_slots("unknown") == frozenset()
    with workspace_scope(org + 1):
        assert assigned_slots("alice") == frozenset()
    monkeypatch.setenv("OMNIGENT_STUDIO_LOCAL_FALLBACK", "1")
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: pytest.fail("unauthorized fallback"))
    ) as client:
        with pytest.raises(PoolExhausted):
            bob.launch_profile("codex-native", "session", client)
    policy.write_text("null")
    with pytest.raises(ValueError):
        assigned_slots("alice")


def reject_quota():
    raise SeatQuota()
