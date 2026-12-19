"""Validate the AWS identity before using live clients."""

from typing import Any


class UnsafeAwsIdentity(RuntimeError):
    """The configured identity cannot safely operate StageGuard."""


def checked_identity(session: Any, region: str) -> dict[str, str]:
    identity = session.client("sts", region_name=region).get_caller_identity()
    arn = identity.get("Arn", "")
    if not arn or arn.endswith(":root"):
        raise UnsafeAwsIdentity("Use a restricted IAM role or non-root identity")
    if not identity.get("Account"):
        raise UnsafeAwsIdentity("AWS account identity could not be verified")
    return identity
