"""Tests for guarded live enrollment and AWS identity validation."""

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import enroll
from app.aws_access import UnsafeAwsIdentity, checked_identity
from app.models import Base, ManagedResource


def _session_for(arn):
    identity = {"Arn": arn, "Account": "123456789012"}
    return SimpleNamespace(client=lambda *args, **kwargs: SimpleNamespace(
        get_caller_identity=lambda: identity
    ))


def test_root_identity_is_rejected():
    with pytest.raises(UnsafeAwsIdentity):
        checked_identity(_session_for("arn:aws:iam::123456789012:root"), "us-east-1")


def test_role_identity_is_accepted():
    identity = checked_identity(
        _session_for("arn:aws:sts::123456789012:assumed-role/StageGuard/session"), "us-east-1"
    )
    assert identity["Account"] == "123456789012"


def test_enrollment_only_writes_the_selected_tagged_resource(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(enroll, "SessionLocal", sessions)
    aws = _session_for("arn:aws:sts::123456789012:assumed-role/StageGuard/session")
    monkeypatch.setattr(enroll.boto3, "Session", lambda **kwargs: aws)
    monkeypatch.setattr(enroll, "discover_managed_resources", lambda *args: [
        {"resource_type": "ec2", "resource_id": "i-selected", "aws_account_id": "123456789012",
         "region": "us-east-1", "status": "running", "tags": {"stageguard:managed": "true"}},
        {"resource_type": "ec2", "resource_id": "i-other", "aws_account_id": "123456789012",
         "region": "us-east-1", "status": "running", "tags": {"stageguard:managed": "true"}},
    ])
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    monkeypatch.setenv("STAGEGUARD_DEMO_MODE", "false")
    monkeypatch.setattr("sys.argv", ["enroll", "--profile", "stageguard-dev", "--region",
                                      "us-east-1", "--type", "ec2", "--resource-id", "i-selected"])
    assert enroll.main() == 0
    with sessions() as db:
        assert [row.resource_id for row in db.scalars(select(ManagedResource))] == ["i-selected"]
    engine.dispose()
