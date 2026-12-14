"""Validate that the moto AWS test environment is available."""

import boto3
from moto import mock_aws


@mock_aws
def test_moto_provides_isolated_ec2_client() -> None:
    client = boto3.client("ec2", region_name="us-east-1")
    assert client.describe_instances()["Reservations"] == []
