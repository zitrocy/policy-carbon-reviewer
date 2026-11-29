"""Terraform plan JSON parsing.

Supported resource types are listed in SUPPORTED_RESOURCE_TYPES. Every other
resource type is reported as unsupported instead of being silently skipped.
Missing or malformed fields become explicit issues; nothing is guessed.

Multi-region and dual-region storage locations are not mapped to a single
region in the official carbon catalog, so they are flagged rather than
approximated.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Region-bearing Google Cloud types this reviewer can apply a policy gate to.
# Impact estimation is a separate decision (see ESTIMABLE_RESOURCE_TYPES).
SUPPORTED_RESOURCE_TYPES = {
    "google_compute_instance",
    "google_sql_database_instance",
    "google_container_cluster",
    "google_container_node_pool",
    "google_cloud_run_service",
    "google_cloud_run_v2_service",
    "google_storage_bucket",
}

# Types for which a vCPU/machine-shape estimate is defensible.
ESTIMABLE_RESOURCE_TYPES = {
    "google_compute_instance",
    "google_sql_database_instance",
    "google_container_node_pool",
}

# GCS multi-regions and documented dual-region codes. These are not single
# regions in the official per-region carbon catalog, so we do not invent a
# stand-in region or a blended intensity.
# Multi-regions: https://cloud.google.com/storage/docs/locations
# Dual-regions use short codes (NAM4, EUR4, ASIA1, ...) or "REGION+REGION".
MULTI_OR_DUAL_REGION_LOCATIONS = {
    "us",
    "eu",
    "asia",
    "nam4",
    "nam5",
    "eur4",
    "eur5",
    "eur7",
    "eur8",
    "asia1",
    "asia2",
}


@dataclass
class ResourceChange:
    address: str
    resource_type: str
    actions: list[str]
    before_zone: str | None
    after_zone: str | None
    before_region: str | None
    after_region: str | None
    machine_type: str | None
    supported: bool
    node_count: int | None = None
    estimate_impact: bool = True


@dataclass
class ParseResult:
    changes: list[ResourceChange] = field(default_factory=list)
    unsupported: list[dict] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    @property
    def candidate_regions(self) -> list[str]:
        """Distinct after-regions from supported, non-delete changes."""
        seen: list[str] = []
        for change in self.changes:
            if not change.supported:
                continue
            if change.actions in (["delete"], ["no-op"], ["read"]):
                continue
            if change.after_region and change.after_region not in seen:
                seen.append(change.after_region)
        return seen

    @property
    def baseline_region(self) -> str | None:
        """Region the workload runs in today: first before-region seen."""
        for change in self.changes:
            if change.supported and change.before_region:
                return change.before_region
        return None


def zone_to_region(zone: str) -> str | None:
    """asia-northeast1-a -> asia-northeast1. Returns None if not zone-shaped."""
    parts = zone.rsplit("-", 1)
    if len(parts) == 2 and len(parts[1]) == 1 and parts[1].isalpha() and parts[0]:
        return parts[0]
    return None


def _first_block(state: dict, key: str) -> dict | None:
    """Terraform JSON may serialize a single block as a dict or a one-item list."""
    value = state.get(key)
    if isinstance(value, dict):
        return value
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return value[0]
    return None


def _raw_location(state: object) -> str | None:
    """Pull a zone, region, or location string from a resource state.

    Preference order matches pre-expansion Compute Engine parsing (zone, then
    region) and then the `location` field used by GKE, Cloud Run, and GCS.
    """
    if not isinstance(state, dict):
        return None
    for key in ("zone", "region", "location"):
        value = state.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    settings = _first_block(state, "settings")
    if settings:
        pref = _first_block(settings, "location_preference")
        if pref:
            zone = pref.get("zone")
            if isinstance(zone, str) and zone.strip():
                return zone.strip()
    return None


def is_multi_or_dual_region(location: str) -> bool:
    """True when a location cannot be mapped to one catalog region honestly."""
    if not location:
        return False
    lowered = location.strip().lower()
    if "+" in lowered or "," in lowered:
        return True
    return lowered in MULTI_OR_DUAL_REGION_LOCATIONS


def location_to_region(location: str | None) -> tuple[str | None, str | None]:
    """Convert a raw location to a single region ID.

    Returns (region, issue). issue is set when the location is a multi-region
    or dual-region and therefore not guessed. Unknown single-region-shaped
    IDs are passed through so the policy gate can report them as unrecognized.
    """
    if not location or not isinstance(location, str):
        return None, None
    raw = location.strip()
    if not raw:
        return None, None
    if is_multi_or_dual_region(raw):
        return None, (
            f"location '{raw}' is a multi-region or dual-region, not a single "
            "region in the official carbon catalog; not guessed."
        )
    as_region = zone_to_region(raw) or raw
    # Catalog IDs are lowercase (asia-northeast1). GCS locations are often
    # uppercase; normalize so a regional bucket can be gated and ranked.
    if as_region.lower() != as_region and "-" in as_region:
        as_region = as_region.lower()
    return as_region, None


def _extract_zone(state: object) -> str | None:
    if isinstance(state, dict):
        zone = state.get("zone")
        if isinstance(zone, str) and zone:
            return zone
        region = state.get("region")
        if isinstance(region, str) and region:
            return region  # already a region; zone_to_region will leave it as-is below
        location = state.get("location")
        if isinstance(location, str) and location:
            return location
        settings = _first_block(state, "settings")
        if settings:
            pref = _first_block(settings, "location_preference")
            if pref:
                z = pref.get("zone")
                if isinstance(z, str) and z:
                    return z
    return None


def _extract_region(state: object) -> tuple[str | None, str | None]:
    raw = _raw_location(state)
    return location_to_region(raw)


def _extract_machine_type(state: object, resource_type: str) -> str | None:
    if not isinstance(state, dict):
        return None
    if resource_type == "google_sql_database_instance":
        settings = _first_block(state, "settings")
        if settings:
            tier = settings.get("tier")
            if isinstance(tier, str) and tier.strip():
                return tier.strip().rsplit("/", 1)[-1]
        return None
    if resource_type == "google_container_node_pool":
        node_config = _first_block(state, "node_config")
        if node_config:
            machine_type = node_config.get("machine_type")
            if isinstance(machine_type, str) and machine_type.strip():
                return machine_type.strip().rsplit("/", 1)[-1]
        return None
    machine_type = state.get("machine_type")
    if isinstance(machine_type, str) and machine_type:
        return machine_type.rsplit("/", 1)[-1]
    return None


def _extract_node_count(state: object) -> int | None:
    """Explicit node count only. Autoscaling min/max is not used."""
    if not isinstance(state, dict):
        return None
    for key in ("node_count", "initial_node_count"):
        value = state.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
        if isinstance(value, float) and value.is_integer() and value >= 0:
            return int(value)
    return None


def parse_plan(plan: object) -> ParseResult:
    result = ParseResult()
    if not isinstance(plan, dict):
        result.issues.append("Plan input is not a JSON object.")
        return result

    resource_changes = plan.get("resource_changes")
    if not isinstance(resource_changes, list):
        result.issues.append(
            "Plan JSON has no 'resource_changes' list. "
            "Pass the output of `terraform show -json <plan>`."
        )
        return result

    if not resource_changes:
        result.issues.append("Plan JSON contains an empty 'resource_changes' list.")
        return result

    for index, entry in enumerate(resource_changes):
        if not isinstance(entry, dict):
            result.issues.append(f"resource_changes[{index}] is not an object; skipped.")
            continue

        address = entry.get("address") if isinstance(entry.get("address"), str) else f"resource_changes[{index}]"
        resource_type = entry.get("type") if isinstance(entry.get("type"), str) else None
        change = entry.get("change") if isinstance(entry.get("change"), dict) else {}

        if resource_type is None:
            result.issues.append(f"{address}: missing resource type; skipped.")
            continue

        actions = change.get("actions")
        if not isinstance(actions, list) or not all(isinstance(a, str) for a in actions):
            result.issues.append(f"{address}: missing or invalid change.actions; skipped.")
            continue

        if actions in (["no-op"], ["read"]):
            continue

        if resource_type not in SUPPORTED_RESOURCE_TYPES:
            result.unsupported.append(
                {"address": address, "type": resource_type, "actions": actions}
            )
            continue

        before_state = change.get("before")
        after_state = change.get("after")
        before_region, before_issue = _extract_region(before_state)
        after_region, after_issue = _extract_region(after_state)

        if before_issue:
            result.issues.append(f"{address}: {before_issue}")
        if after_issue:
            result.issues.append(f"{address}: {after_issue}")

        if actions != ["delete"] and after_region is None and not after_issue:
            result.issues.append(
                f"{address}: no zone/region in the after state; region unknown, not guessed."
            )

        machine_type = _extract_machine_type(after_state, resource_type) or _extract_machine_type(
            before_state, resource_type
        )
        node_count = None
        if resource_type == "google_container_node_pool":
            node_count = _extract_node_count(after_state)
            if node_count is None:
                node_count = _extract_node_count(before_state)

        result.changes.append(
            ResourceChange(
                address=address,
                resource_type=resource_type,
                actions=actions,
                before_zone=_extract_zone(before_state),
                after_zone=_extract_zone(after_state),
                before_region=before_region,
                after_region=after_region,
                machine_type=machine_type,
                supported=True,
                node_count=node_count,
                estimate_impact=resource_type in ESTIMABLE_RESOURCE_TYPES,
            )
        )

    if not result.changes and not result.unsupported and not result.issues:
        result.issues.append("No usable resource changes found in the plan.")

    return result
