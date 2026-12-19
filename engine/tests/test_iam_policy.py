"""Check the checked-in policy's mutation guardrails without contacting AWS."""

import json
from pathlib import Path


def test_policy_requires_management_tag_for_all_mutations():
    policy_path = Path(__file__).resolve().parents[2] / "infra" / "iam-policy.json"
    statements = json.loads(policy_path.read_text(encoding="utf-8"))["Statement"]
    expected_actions = {
        "ec2:StartInstances",
        "ec2:StopInstances",
        "rds:StartDBInstance",
        "rds:StopDBInstance",
    }
    allowed_mutations = set()
    denied_mutations = set()
    read_actions = {
        "ec2:DescribeInstances",
        "ec2:DescribeTags",
        "rds:DescribeDBInstances",
        "rds:ListTagsForResource",
    }
    for statement in statements:
        actions = set(statement["Action"])
        assert actions <= expected_actions | read_actions
        mutations = actions & expected_actions
        if not mutations:
            continue
        assert actions == mutations
        condition = statement["Condition"]
        if statement["Effect"] == "Allow":
            assert condition["StringEquals"]["aws:ResourceTag/stageguard:managed"] == "true"
            allowed_mutations.update(mutations)
        else:
            assert statement["Effect"] == "Deny"
            assert statement["Resource"] == "*"
            assert condition["StringNotEquals"]["aws:ResourceTag/stageguard:managed"] == "true"
            denied_mutations.update(mutations)

    assert allowed_mutations == denied_mutations == expected_actions
