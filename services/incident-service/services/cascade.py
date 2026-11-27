"""Cascade engine — rule-based child incident spawning with depth limit and delay support."""

import logging

from datetime import datetime, timedelta

from _common.airport_config import load_airport_runtime_config
from services.incident_runtime import state

logger = logging.getLogger(__name__)

CASCADE_MAX_DEPTH = load_airport_runtime_config().operations.cascade_max_depth

SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}

# ── Cascade rules table ─────────────────────────────────────
# Each parent type maps to a list of rules. Each rule defines:
#   child_type:     the type of child incident to create
#   min_severity:   parent must be at least this severe
#   delay_sim_min:  ignored for now (instant cascade)
#   child_severity: severity assigned to the child

CASCADE_RULES: dict[str, list[dict]] = {
    "runway_incursion": [
        {
            "child_type": "runway_closure_holding_stack",
            "min_severity": "high",
            "delay_sim_min": 0,
            "child_severity": "high",
        },
    ],
    "runway_closure_holding_stack": [
        {
            "child_type": "departure_ground_stop",
            "min_severity": "high",
            "delay_sim_min": 1,
            "child_severity": "medium",
        },
    ],
    "departure_ground_stop": [
        {
            "child_type": "gate_congestion",
            "min_severity": "medium",
            "delay_sim_min": 2,
            "child_severity": "low",
        },
    ],
    "baggage_fire": [
        {
            "child_type": "make_up_zone_offline",
            "min_severity": "medium",
            "delay_sim_min": 0,
            "child_severity": "medium",
        },
    ],
    "make_up_zone_offline": [
        {
            "child_type": "flight_baggage_not_loaded",
            "min_severity": "medium",
            "delay_sim_min": 0,
            "child_severity": "low",
        },
    ],
    "security_breach": [
        {
            "child_type": "zone_lockdown",
            "min_severity": "medium",
            "delay_sim_min": 0,
            "child_severity": "medium",
        },
    ],
    "zone_lockdown": [
        {
            "child_type": "security_queue_frozen",
            "min_severity": "medium",
            "delay_sim_min": 0,
            "child_severity": "medium",
        },
    ],
    "security_queue_frozen": [
        {
            "child_type": "boarding_delayed",
            "min_severity": "medium",
            "delay_sim_min": 5,
            "child_severity": "low",
        },
    ],
    "boarding_delayed": [
        {
            "child_type": "flight_delayed",
            "min_severity": "low",
            "delay_sim_min": 0,
            "child_severity": "low",
        },
    ],
    "severe_weather": [
        {
            "child_type": "runway_capacity_reduction",
            "min_severity": "medium",
            "delay_sim_min": 0,
            "child_severity": "medium",
        },
    ],
    "runway_capacity_reduction": [
        {
            "child_type": "holding_stack",
            "min_severity": "medium",
            "delay_sim_min": 0,
            "child_severity": "low",
        },
    ],
    "holding_stack": [
        {
            "child_type": "departure_ground_delay",
            "min_severity": "low",
            "delay_sim_min": 0,
            "child_severity": "low",
        },
    ],
    "departure_ground_delay": [
        {
            "child_type": "flight_delays_cascade",
            "min_severity": "low",
            "delay_sim_min": 0,
            "child_severity": "low",
        },
    ],
    "system_failure": [
        {
            "child_type": "baggage_throughput_reduction",
            "min_severity": "medium",
            "delay_sim_min": 0,
            "child_severity": "low",
        },
    ],
    "baggage_throughput_reduction": [
        {
            "child_type": "make_up_delay",
            "min_severity": "low",
            "delay_sim_min": 0,
            "child_severity": "low",
        },
    ],
    "make_up_delay": [
        {
            "child_type": "flight_baggage_not_loaded",
            "min_severity": "low",
            "delay_sim_min": 0,
            "child_severity": "low",
        },
    ],
    "security_congestion": [
        {
            "child_type": "boarding_delayed",
            "min_severity": "medium",
            "delay_sim_min": 0,
            "child_severity": "low",
        },
    ],
}

def _check_and_mark_cascaded(incident_id: str) -> bool:
    """A parent can schedule children once within its owning transaction."""

    seen = state().cascaded_this_input
    if incident_id in seen:
        return True
    seen.add(incident_id)
    return False


def get_pending_cascades() -> list[tuple[datetime, dict, dict]]:
    """Return the pending cascades list (for inspection/testing)."""
    return state().pending_cascades


async def fire_pending_cascades(sim_time: datetime) -> None:
    """Fire any pending cascades whose delay has elapsed. Called on each tick."""
    pending = get_pending_cascades()
    fired = []
    remaining = []
    for fire_at, rule, parent in pending:
        if sim_time >= fire_at:
            fired.append((rule, parent))
        else:
            remaining.append((fire_at, rule, parent))
    pending[:] = remaining

    for rule, parent in fired:
        from services.lifecycle import create_incident
        depth = parent.get("cascade_depth", 0)
        await create_incident(
            type=rule["child_type"],
            severity=rule["child_severity"],
            location=parent["location"],
            trigger="cascade",
            sim_time=sim_time,
            description=f"Cascade from {parent['type']} at {parent['location']}",
            cascade_depth=depth + 1,
            parent_id=parent["id"],
        )
        logger.info(
            "Delayed cascade fired: %s → %s (depth %d → %d, delay=%dm)",
            parent["type"], rule["child_type"], depth, depth + 1,
            rule.get("delay_sim_min", 0),
        )


async def evaluate_cascades(parent: dict, sim_time: datetime) -> None:
    """Evaluate cascade rules for a parent incident and spawn child incidents.

    Each incident type maps to a list of cascade rules (see ``CASCADE_RULES``).
    Rules with ``delay_sim_min > 0`` are queued; rules with ``0`` fire immediately.
    Cascade depth is capped at ``CASCADE_MAX_DEPTH`` (default 5) to prevent runaway.
    A cycle-prevention set ensures each incident cascades at most once.
    """
    depth = parent.get("cascade_depth", 0)

    if depth >= CASCADE_MAX_DEPTH:
        logger.debug(
            "Cascade depth limit reached (%d) for %s — no children created",
            depth, parent["id"][:8],
        )
        return

    if _check_and_mark_cascaded(parent["id"]):
        return

    rules = CASCADE_RULES.get(parent["type"], [])
    if not rules:
        return

    parent_severity_rank = SEVERITY_RANK.get(parent["severity"], 0)

    for rule in rules:
        min_rank = SEVERITY_RANK.get(rule["min_severity"], 0)
        if parent_severity_rank < min_rank:
            continue

        delay = rule.get("delay_sim_min", 0)

        if delay > 0:
            fire_at = sim_time + timedelta(minutes=delay)
            get_pending_cascades().append((fire_at, rule, parent))
            logger.info(
                "Cascade queued: %s → %s in %dm (fires at %s)",
                parent["type"], rule["child_type"], delay, fire_at.isoformat(),
            )
        else:
            # Immediate cascade
            from services.lifecycle import create_incident

            await create_incident(
                type=rule["child_type"],
                severity=rule["child_severity"],
                location=parent["location"],
                trigger="cascade",
                sim_time=sim_time,
                description=f"Cascade from {parent['type']} at {parent['location']}",
                cascade_depth=depth + 1,
                parent_id=parent["id"],
            )

            logger.info(
                "Cascade: %s → %s (depth %d → %d)",
                parent["type"], rule["child_type"], depth, depth + 1,
            )
