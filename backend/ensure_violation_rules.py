"""Required ViolationRule rows.

This module is imported by:
- backend/app/main.py (startup upsert)

The repository historically stored the canonical rule list in seed snapshots.
To avoid duplicating a large static list here, we load the base rules from the
latest snapshot (when available) and then append any code-defined additions.

If the snapshot is missing/unreadable, we fall back to a minimal list.
"""

from __future__ import annotations

import json
from pathlib import Path


def _update_rule_fields(
    rules: list[dict[str, object]],
    rule_code: str,
    **fields: object,
) -> None:
    code = str(rule_code or "").strip()
    if not code:
        return
    for r in rules:
        if str(r.get("rule_code") or "").strip() == code:
            for k, v in fields.items():
                r[k] = v
            return


def _load_rules_from_snapshot() -> list[dict[str, object]]:
    candidates = [
        Path(__file__).resolve().parent / "seed_data" / "_db_snapshot_latest.json",
        Path(__file__).resolve().parent / "seed_data" / "_export_from_db.json",
    ]

    for p in candidates:
        try:
            if not p.exists():
                continue
            data = json.loads(p.read_text(encoding="utf-8"))
            rules = data.get("violation_rules")
            if isinstance(rules, list) and rules:
                # Normalize to dict objects.
                out: list[dict[str, object]] = []
                for r in rules:
                    if isinstance(r, dict) and r.get("rule_code"):
                        out.append(r)
                if out:
                    return out
        except Exception:
            continue

    return []


_base_rules = _load_rules_from_snapshot()

if not _base_rules:
    _base_rules = [
        {
            "rule_code": "SC1",
            "rule_name": "Professor preferred timeslots",
            "constraint_type": "soft",
            "enabled": True,
            "penalty_points": 10,
            "description": "Prefer professor preferred timeslots when specified.",
        },
        {
            "rule_code": "SC2",
            "rule_name": "Teaching load cap",
            "constraint_type": "soft",
            "enabled": True,
            "penalty_points": 15,
            "description": "Discourage professor overload beyond max teaching units.",
        },
        {
            "rule_code": "SC3",
            "rule_name": "Custodian availability",
            "constraint_type": "soft",
            "enabled": True,
            "penalty_points": 10,
            "description": "Prefer classes within custodian working hours when a room has a custodian.",
        },
        {
            "rule_code": "SC4",
            "rule_name": "1st and 2nd Year Night Class Avoidance",
            "constraint_type": "soft",
            "enabled": True,
            "penalty_points": 10,
            "description": "First-year and Second-year classes may be avoided from being scheduled at or after 18:00 (6:00pm).",
        },
    ]


# HC19 is deprecated and should no longer be seeded or exposed in the UI.
_base_rules = [
    r for r in _base_rules if str(r.get("rule_code") or "").strip().upper() != "HC19"
]


# Normalize canonical SC4 fields when loaded from snapshots.
_update_rule_fields(
    _base_rules,
    "SC4",
    penalty_points=10,
    rule_name="1st and 2nd Year Night Class Avoidance",
    constraint_type="soft",
    description="First-year and Second-year classes may be avoided from being scheduled at or after 18:00 (6:00pm).",
)


def _ensure_rule(rules: list[dict[str, object]], rule: dict[str, object]) -> None:
    code = str(rule.get("rule_code") or "").strip()
    if not code:
        return
    if any(str(r.get("rule_code") or "").strip() == code for r in rules):
        return
    rules.append(rule)


# HC10: Professor Mastery should remain a hard, high-priority rule.
_ensure_rule(
    _base_rules,
    {
        "rule_code": "HC10",
        "rule_name": "Professor Mastery",
        "constraint_type": "hard",
        "enabled": True,
        "penalty_points": 30,
        "description": "Professors must only teach courses included in their mastery. Cross-department teaching is allowed.",
    },
)

# Keep HC10 semantics + penalty in sync even when loaded from older snapshots.
_update_rule_fields(
    _base_rules,
    "HC10",
    rule_name="Professor Mastery",
    constraint_type="hard",
    penalty_points=30,
    description="Professors must only teach courses included in their mastery. Cross-department teaching is allowed.",
)


# HC11: omitted from active enforcement; retained as a stable historical identifier.
_ensure_rule(
    _base_rules,
    {
        "rule_code": "HC11",
        "rule_name": "Omitted: Multiple Sections for Oversize",
        "constraint_type": "hard",
        "enabled": False,
        "penalty_points": 0,
        "description": "Omitted from active enforcement. Oversize section splitting was removed from the final scheduling workflow; HC11 is retained only as a historical rule identifier.",
    },
)


# Keep HC11 omission metadata in sync even when loaded from older snapshots.
_update_rule_fields(
    _base_rules,
    "HC11",
    rule_name="Omitted: Multiple Sections for Oversize",
    constraint_type="hard",
    enabled=False,
    penalty_points=0,
    description="Omitted from active enforcement. Oversize section splitting was removed from the final scheduling workflow; HC11 is retained only as a historical rule identifier.",
)


# HC20: keep the manually-added consecutive 3-hour rule in the canonical catalog.
_ensure_rule(
    _base_rules,
    {
        "rule_code": "HC20",
        "rule_name": "No Two Consecutive 3-Hour Classes",
        "constraint_type": "hard",
        "enabled": True,
        "penalty_points": 35,
        "description": "A section must not have two back-to-back 3-hour classes on the same day.",
    },
)


# Keep HC20 semantics + penalty in sync even when loaded from older snapshots.
_update_rule_fields(
    _base_rules,
    "HC20",
    rule_name="No Two Consecutive 3-Hour Classes",
    constraint_type="hard",
    penalty_points=35,
    description="A section must not have two back-to-back 3-hour classes on the same day.",
)


# SC5: Professor gap (triple-based, duration-aware)
_ensure_rule(
    _base_rules,
    {
        "rule_code": "SC5",
        "rule_name": "Professor time gap",
        "constraint_type": "soft",
        "enabled": True,
        "penalty_points": 10,
        "description": "Prefer breaks (class–free–class) for the same professor on the same day, but penalize only when the middle (idle) slot duration exceeds 90 minutes.",
    },
)


# SC6: Teaching Days Gap (<=4 days/week preferred; consecutive days preferred)
_ensure_rule(
    _base_rules,
    {
        "rule_code": "SC6",
        "rule_name": "Teaching days gap",
        "constraint_type": "soft",
        "enabled": True,
        "penalty_points": 10,
        "description": "Prefer each professor to teach on no more than 4 days per week, and prefer those teaching days to be consecutive (clustered into a continuous block).",
    },
)


# SC7: avoid Saturday classes for all year levels.
_ensure_rule(
    _base_rules,
    {
        "rule_code": "SC7",
        "rule_name": "Saturday avoidance",
        "constraint_type": "soft",
        "enabled": True,
        "penalty_points": 10,
        "description": "Discourage classes scheduled on Saturday.",
    },
)


# Keep SC6 semantics + penalty in sync even when loaded from older snapshots.
_update_rule_fields(
    _base_rules,
    "SC6",
    penalty_points=10,
    rule_name="Teaching days gap",
    constraint_type="soft",
    description="Prefer each professor to teach on no more than 4 days per week, and prefer those teaching days to be consecutive (clustered into a continuous block).",
)


# Keep SC7 semantics + penalty in sync even when loaded from older snapshots.
_update_rule_fields(
    _base_rules,
    "SC7",
    penalty_points=10,
    rule_name="Saturday avoidance",
    constraint_type="soft",
    description="Discourage classes scheduled on Saturday.",
)


# Exported symbol used by the app.
REQUIRED_RULES: list[dict[str, object]] = list(_base_rules)
