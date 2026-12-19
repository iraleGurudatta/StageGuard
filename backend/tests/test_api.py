"""HTTP-level integration tests for the StageGuard API."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from stageguard_engine.demo import DemoSimulator

from app.database import get_db
from app.main import app
from app.models import AuditLog, Base, ManagedResource


@pytest.fixture
def api_state(monkeypatch):
    monkeypatch.setenv("STAGEGUARD_API_TOKEN", "test-access-token")
    monkeypatch.delenv("STAGEGUARD_DEMO_MODE", raising=False)
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(test_engine)
    testing_sessions = sessionmaker(bind=test_engine, expire_on_commit=False)

    def override_get_db():
        session = testing_sessions()
        try:
            yield session
        finally:
            session.close()

    simulator = DemoSimulator(region="us-east-1")
    prior_clients = app.state.aws_clients
    prior_simulator = app.state.demo_simulator
    app.state.aws_clients = (simulator.ec2_client, simulator.rds_client)
    app.state.demo_simulator = simulator
    app.dependency_overrides[get_db] = override_get_db
    yield testing_sessions, simulator
    app.dependency_overrides.clear()
    app.state.aws_clients = prior_clients
    app.state.demo_simulator = prior_simulator
    test_engine.dispose()


@pytest_asyncio.fixture
async def client(api_state):
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://stageguard.test",
        headers={"Authorization": "Bearer test-access-token"},
    ) as async_client:
        yield async_client


def _seed_resource(
    testing_sessions,
    *,
    resource_id: str = "i-0a1234567890abcde",
    resource_type: str = "ec2",
    status: str = "running",
    tags: dict | None = None,
) -> ManagedResource:
    with testing_sessions() as session:
        resource = ManagedResource(
            aws_account_id="123456789012",
            region="us-east-1",
            resource_type=resource_type,
            resource_id=resource_id,
            arn=None,
            name=resource_id,
            status=status,
            is_enabled=True,
            tags=tags or {"stageguard:managed": "true"},
        )
        session.add(resource)
        session.commit()
        session.refresh(resource)
        return resource


@pytest.mark.asyncio
async def test_get_resources_returns_persisted_resources(client, api_state):
    testing_sessions, _ = api_state
    resource = _seed_resource(testing_sessions)

    response = await client.get("/api/resources")

    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    assert payload[0]["id"] == str(resource.id)
    assert payload[0]["resource_id"] == resource.resource_id
    assert payload[0]["status"] == "running"


@pytest.mark.asyncio
async def test_api_requires_a_token_for_live_access(client, monkeypatch):
    response = await client.get("/api/resources", headers={"Authorization": "Bearer wrong"})
    assert response.status_code == 401
    monkeypatch.delenv("STAGEGUARD_API_TOKEN")
    assert (await client.get("/api/resources")).status_code == 503
    monkeypatch.setenv("STAGEGUARD_DEMO_MODE", "true")
    assert (await client.get("/api/resources")).status_code == 200


@pytest.mark.asyncio
async def test_reconcile_cannot_stop_unmanaged_resource_even_with_forged_database_tag(
    client, api_state, monkeypatch
):
    testing_sessions, simulator = api_state
    resource = _seed_resource(testing_sessions, resource_id="i-0c1234567890abcde")
    monkeypatch.setenv("STAGEGUARD_SCHEDULE_TIMEZONE", "UTC")
    monkeypatch.setenv("STAGEGUARD_SCHEDULE_WEEKDAYS", str((datetime.now(UTC).weekday() + 1) % 7))

    response = await client.post("/api/reconcile")

    assert response.status_code == 200
    assert response.json()["actions"] == []
    assert response.json()["skipped"][0]["resource_id"] == resource.resource_id
    assert simulator.ec2_instances[resource.resource_id]["_status"] == "running"


@pytest.mark.asyncio
async def test_wake_rejects_unmanaged_resource_without_creating_override(client, api_state):
    testing_sessions, _ = api_state
    resource = _seed_resource(testing_sessions, resource_id="i-0c1234567890abcde")

    response = await client.post(f"/api/resources/{resource.id}/wake")

    assert response.status_code == 409
    with testing_sessions() as session:
        assert session.get(ManagedResource, resource.id).wake_override_until is None


@pytest.mark.asyncio
async def test_demo_mode_seeds_tagged_sample_resources(client, monkeypatch):
    monkeypatch.setenv("STAGEGUARD_DEMO_MODE", "true")

    response = await client.get("/api/resources")

    assert response.status_code == 200
    resources = response.json()
    assert len(resources) == 6
    assert all(item["tags"].get("stageguard:managed") == "true" for item in resources)
    assert all(item["resource_id"] != "i-0c1234567890abcde" for item in resources)


@pytest.mark.asyncio
async def test_wake_sets_two_hour_override_and_starts_stopped_resource(client, api_state):
    testing_sessions, simulator = api_state
    resource = _seed_resource(testing_sessions, resource_id="i-0b1234567890abcde", status="stopped")

    response = await client.post(f"/api/resources/{resource.id}/wake")

    assert response.status_code == 200
    payload = response.json()
    assert payload["override_minutes"] == 120
    assert payload["resource"]["status"] == "running"
    assert payload["actions"][0]["action"] == "ec2_start"
    override_until = datetime.fromisoformat(payload["resource"]["wake_override_until"])
    if override_until.tzinfo is None:
        override_until = override_until.replace(tzinfo=UTC)
    assert timedelta(hours=1, minutes=59) < override_until - datetime.now(UTC) < timedelta(
        hours=2, minutes=1
    )
    assert simulator.ec2_instances[resource.resource_id]["_status"] == "running"


@pytest.mark.asyncio
async def test_schedules_can_be_created_and_listed(client):
    created = await client.post(
        "/api/schedules",
        json={
            "name": "weekday-daytime",
            "cron_expression": "0 9 * * 1-5",
            "timezone": "Asia/Kolkata",
            "is_enabled": True,
        },
    )

    assert created.status_code == 201
    assert created.json()["timezone"] == "Asia/Kolkata"
    listed = await client.get("/api/schedules")
    assert listed.status_code == 200
    assert [item["name"] for item in listed.json()] == ["weekday-daytime"]


@pytest.mark.asyncio
async def test_invalid_schedule_cannot_trigger_reconciliation(client, api_state, monkeypatch):
    testing_sessions, simulator = api_state
    resource = _seed_resource(testing_sessions)
    response = await client.post(
        "/api/schedules",
        json={"name": "invalid", "cron_expression": "0 9 * * 1-5", "active_end": "09:00"},
    )
    assert response.status_code == 422
    monkeypatch.setenv("STAGEGUARD_SCHEDULE_START", "invalid")
    response = await client.post("/api/reconcile")
    assert response.status_code == 503
    assert simulator.ec2_instances[resource.resource_id]["_status"] == "running"


@pytest.mark.asyncio
async def test_reconcile_dry_run_does_not_mutate_aws_or_database(
    client, api_state, monkeypatch
):
    testing_sessions, simulator = api_state
    resource = _seed_resource(testing_sessions, status="stopped")
    simulator.ec2_instances[resource.resource_id]["_status"] = "stopped"
    monkeypatch.setenv("STAGEGUARD_SCHEDULE_TIMEZONE", "UTC")
    monkeypatch.setenv("STAGEGUARD_SCHEDULE_WEEKDAYS", "0,1,2,3,4,5,6")
    monkeypatch.setenv("STAGEGUARD_SCHEDULE_START", "00:00")
    monkeypatch.setenv("STAGEGUARD_SCHEDULE_END", "23:59")

    response = await client.post("/api/reconcile?dry_run=true")

    assert response.status_code == 200
    payload = response.json()
    assert payload["dry_run"] is True
    assert any(item["resource_id"] == resource.resource_id for item in payload["actions"])
    assert simulator.ec2_instances[resource.resource_id]["_status"] == "stopped"
    with testing_sessions() as session:
        stored = session.get(ManagedResource, resource.id)
        assert stored is not None
        assert stored.status == "stopped"


@pytest.mark.asyncio
async def test_savings_summary_converts_saved_hours_to_usd_and_inr(
    client, api_state, monkeypatch
):
    testing_sessions, _ = api_state
    resource = _seed_resource(
        testing_sessions,
        status="stopped",
        tags={"stageguard:managed": "true", "hourly_cost_usd": 0.25},
    )
    with testing_sessions() as session:
        session.add(
            AuditLog(
                managed_resource_id=resource.id,
                action="ec2_stop",
                actor="test",
                outcome="succeeded",
                details={},
                occurred_at=datetime.now(UTC) - timedelta(hours=2),
            )
        )
        session.commit()
    monkeypatch.setenv("STAGEGUARD_USD_INR_RATE", "80")

    response = await client.get("/api/savings/summary")

    assert response.status_code == 200
    payload = response.json()
    assert 1.9 <= payload["hours_saved"] <= 2.1
    assert 0.47 <= payload["estimated_savings_usd"] <= 0.53
    assert payload["estimated_savings_inr"] == pytest.approx(
        payload["estimated_savings_usd"] * 80
    )


@pytest.mark.asyncio
async def test_audit_logs_returns_recent_audit_entries(client, api_state):
    testing_sessions, _ = api_state
    resource = _seed_resource(testing_sessions)
    with testing_sessions() as session:
        session.add(
            AuditLog(
                managed_resource_id=resource.id,
                action="rds_restop",
                actor="scheduler",
                outcome="succeeded",
                details={"reason": "still in sleep window"},
            )
        )
        session.commit()

    response = await client.get("/api/audit-logs")

    assert response.status_code == 200
    assert response.json()[0]["action"] == "rds_restop"
    assert response.json()[0]["details"]["reason"] == "still in sleep window"
