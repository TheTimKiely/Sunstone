"""Cost allocation: attributing each charge to a division, project and use case.

Allocation in FinOps means deciding which part of the organization a charge belongs to, so
spend can be shown, and questioned, per team. Sunstone allocates in this order:

1. A charge's own tags: the division and project tags written on the resource.
2. An allocation rule, for a charge without tags: the first rule in
   src/sunstone/config/allocation_rules.toml that matches it.
3. Otherwise the charge is Untagged. It stays visible, and the share of spend allocated
   (allocation coverage, in metrics.py) says how far the figures by division can be trusted.

The rules live in a reviewed file and are copied into sunstone.allocation_rule by
``load_allocation_rules``. The view sunstone.v_cost_allocated applies them when it is read,
so changing a rule needs no reload of billing data. A rule marked as shared platform covers
tooling that serves the whole company, such as the billing exports.

This is not src/sunstone/allocation.py, which splits charges between workload runs for the
Workload Inspector.
"""

from __future__ import annotations

import logging
import tomllib
from datetime import date
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

ALLOCATION_RULES_PATH = Path(__file__).resolve().parent / "config" / "allocation_rules.toml"

RULE_FIELDS = (
    "allocation_rule_id",
    "priority",
    "description",
    "match_provider_name",
    "match_sub_account_id",
    "match_service_name",
    "match_resource_id_pattern",
    "division_id",
    "project_id",
    "use_case_id",
    "is_shared_platform",
    "valid_from",
    "valid_to",
)
REQUIRED_RULE_FIELDS = (
    "allocation_rule_id",
    "priority",
    "description",
    "division_id",
    "valid_from",
)
MATCH_FIELDS = (
    "match_provider_name",
    "match_sub_account_id",
    "match_service_name",
    "match_resource_id_pattern",
)
USE_CASE_FIELDS = ("use_case_id", "name", "division_id", "project_id", "ai_tool", "value_unit")


def read_allocation_rules(rules_path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read and check the rules file. Returns (use cases, rules), each with every field present.

    Raises ValueError naming the file and rule for an unknown or missing field, a rule with
    no match field, or a repeated rule ID.
    """
    with rules_path.open("rb") as rules_file:
        content = tomllib.load(rules_file)

    use_cases = []
    for use_case in content.get("use_cases", []):
        _check_fields(rules_path, use_case.get("use_case_id"), use_case, USE_CASE_FIELDS)
        missing = [field for field in USE_CASE_FIELDS if field not in use_case]
        if missing:
            raise ValueError(
                f"{rules_path}: use case {use_case.get('use_case_id')!r} is missing {missing}"
            )
        use_cases.append(dict(use_case))

    rules = []
    seen_ids: set[str] = set()
    for rule in content.get("rules", []):
        rule_id = rule.get("allocation_rule_id")
        _check_fields(rules_path, rule_id, rule, RULE_FIELDS)
        missing = [field for field in REQUIRED_RULE_FIELDS if field not in rule]
        if missing:
            raise ValueError(f"{rules_path}: rule {rule_id!r} is missing {missing}")
        if not any(rule.get(field) for field in MATCH_FIELDS):
            raise ValueError(f"{rules_path}: rule {rule_id!r} needs at least one match field")
        if rule_id in seen_ids:
            raise ValueError(f"{rules_path}: rule ID {rule_id!r} appears twice")
        if not isinstance(rule["valid_from"], date):
            raise ValueError(f"{rules_path}: rule {rule_id!r} valid_from must be a date")
        seen_ids.add(rule_id)
        rules.append(
            {
                **dict.fromkeys(RULE_FIELDS),
                "is_shared_platform": False,
                **rule,
            }
        )
    return use_cases, rules


def _check_fields(
    rules_path: Path, entry_id: str | None, entry: dict[str, Any], allowed: tuple[str, ...]
) -> None:
    unknown = sorted(set(entry) - set(allowed))
    if unknown:
        raise ValueError(f"{rules_path}: {entry_id!r} has unknown fields {unknown}")


def load_allocation_rules(conn: Any, rules_path: Path = ALLOCATION_RULES_PATH) -> tuple[int, int]:
    """Replace sunstone.allocation_rule with the rules file, and add its use cases.

    Repeatable: the table always ends up holding exactly the file's rules. The use cases are
    upserted, because other tables refer to them. Runs in one transaction. Returns (use
    cases, rules) loaded.
    """
    use_cases, rules = read_allocation_rules(rules_path)
    try:
        with conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO sunstone.dim_use_case (
                    use_case_id, name, division_id, project_id, ai_tool, value_unit
                ) VALUES (
                    %(use_case_id)s, %(name)s, %(division_id)s, %(project_id)s, %(ai_tool)s,
                    %(value_unit)s
                )
                ON CONFLICT (use_case_id) DO UPDATE SET
                    name = EXCLUDED.name,
                    division_id = EXCLUDED.division_id,
                    project_id = EXCLUDED.project_id,
                    ai_tool = EXCLUDED.ai_tool,
                    value_unit = EXCLUDED.value_unit,
                    updated_at = now()
                """,
                use_cases,
            )
            removed = cursor.execute("DELETE FROM sunstone.allocation_rule").rowcount
            cursor.executemany(
                """
                INSERT INTO sunstone.allocation_rule (
                    allocation_rule_id, priority, description, match_provider_name,
                    match_sub_account_id, match_service_name, match_resource_id_pattern,
                    division_id, project_id, use_case_id, is_shared_platform, valid_from,
                    valid_to
                ) VALUES (
                    %(allocation_rule_id)s, %(priority)s, %(description)s,
                    %(match_provider_name)s, %(match_sub_account_id)s, %(match_service_name)s,
                    %(match_resource_id_pattern)s, %(division_id)s, %(project_id)s,
                    %(use_case_id)s, %(is_shared_platform)s, %(valid_from)s, %(valid_to)s
                )
                """,
                rules,
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.info(
        "Loaded allocation rules from %s to PostgreSQL table sunstone.allocation_rule "
        "(%d rules replacing %d; %d use cases added or updated in sunstone.dim_use_case).",
        rules_path,
        len(rules),
        removed,
        len(use_cases),
    )
    return len(use_cases), len(rules)


ALLOCATED_CHARGES_SQL = """
SELECT
    provider_name,
    charge_category,
    billed_cost,
    effective_cost,
    billing_currency,
    allocation_method,
    is_shared_platform
FROM sunstone.v_cost_allocated
-- Billing periods in the range: start-inclusive, end-exclusive, in UTC.
WHERE billing_period_start >= (%(range_start)s::timestamp AT TIME ZONE 'UTC')
  AND billing_period_start < (%(range_end)s::timestamp AT TIME ZONE 'UTC')
"""


def read_allocated_charges(conn: Any, range_start: date, range_end: date) -> list[dict[str, Any]]:
    """The charges of the billing periods from range_start up to, not including, range_end,
    each with how it was allocated. These are the rows metrics.allocation_coverage takes."""
    cursor = conn.execute(
        ALLOCATED_CHARGES_SQL, {"range_start": range_start, "range_end": range_end}
    )
    names = [column.name for column in cursor.description]
    rows = [dict(zip(names, values, strict=True)) for values in cursor.fetchall()]
    logger.info(
        "Read %d allocated charges from sunstone.v_cost_allocated for billing periods %s up to "
        "%s.",
        len(rows),
        range_start,
        range_end,
    )
    return rows
