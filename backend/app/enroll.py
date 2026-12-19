"""Enroll one explicitly selected, tagged AWS resource without changing AWS state."""

import argparse
import os
import sys
from datetime import UTC, datetime

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import select
from stageguard_engine.discovery import discover_managed_resources

from app.aws_access import UnsafeAwsIdentity, checked_identity
from app.database import SessionLocal
from app.models import ManagedResource


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--type", choices=("ec2", "rds"), required=True)
    parser.add_argument("--resource-id", required=True)
    args = parser.parse_args()
    if not os.getenv("DATABASE_URL"):
        parser.error("Set DATABASE_URL to the live StageGuard database first")
    if os.getenv("STAGEGUARD_DEMO_MODE", "false").strip().lower() == "true":
        parser.error("Use a separate live database with demo mode disabled")

    try:
        aws = boto3.Session(profile_name=args.profile, region_name=args.region)
        account = checked_identity(aws, args.region)["Account"]
        resources = discover_managed_resources(
            aws.client("ec2"), aws.client("rds")
        )
        matches = [
            item for item in resources
            if item["resource_type"] == args.type
            and item["resource_id"] == args.resource_id
            and item.get("aws_account_id") == account
            and item.get("region") == args.region
        ]
        if len(matches) != 1:
            print("Resource not found with the required tag, account and region.", file=sys.stderr)
            return 1
        item = matches[0]
        with SessionLocal.begin() as db:
            existing = db.scalar(select(ManagedResource).where(
                ManagedResource.aws_account_id == account,
                ManagedResource.region == args.region,
                ManagedResource.resource_type == args.type,
                ManagedResource.resource_id == args.resource_id,
            ))
            if existing:
                print("Resource is already enrolled; no changes made.")
                return 0
            tags = dict(item["tags"])
            if args.type == "rds":
                tags["read_replicas"] = item.get("read_replicas", [])
                tags["read_replica_source"] = item.get("read_replica_source")
            db.add(ManagedResource(
                aws_account_id=account,
                region=args.region,
                resource_type=args.type,
                resource_id=args.resource_id,
                arn=item.get("arn"),
                name=item.get("name"),
                status=item["status"],
                tags=tags,
                is_enabled=True,
                last_seen_at=datetime.now(UTC),
            ))
        print(f"Enrolled {args.type} {args.resource_id} in {args.region}.")
        return 0
    except (BotoCoreError, ClientError, UnsafeAwsIdentity) as error:
        print(f"Enrollment failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
