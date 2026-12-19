"""Simple, transparent estimates for avoided hourly AWS compute charges."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class CostCalculator:
    """Estimate savings using configured hourly rates, without querying billing APIs."""

    def __init__(self, hourly_rates: Mapping[str, float] | None = None) -> None:
        self.hourly_rates = dict(hourly_rates or {})

    def hourly_rate(self, resource: Mapping[str, Any]) -> float:
        resource_type = str(resource.get("resource_type", "")).lower()
        rate = self.hourly_rates.get(resource_type, 0.0)
        return max(0.0, float(rate))

    def estimate_savings(self, resources: list[Mapping[str, Any]], hours: float) -> float:
        """Return estimated USD avoided for the given sleep interval."""
        duration = max(0.0, float(hours))
        amount = sum(self.hourly_rate(resource) * duration for resource in resources)
        return round(amount, 2)

    def savings_by_resource(
        self, resources: list[Mapping[str, Any]], hours: float
    ) -> dict[str, float]:
        """Return a per-resource savings estimate for reporting and dry runs."""
        duration = max(0.0, float(hours))
        return {
            str(resource["resource_id"]): round(self.hourly_rate(resource) * duration, 2)
            for resource in resources
        }
