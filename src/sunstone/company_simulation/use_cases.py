"""The ten AI use cases of the mock company, defined once.

A use case is one way a division uses AI on a group of task types, valued in its own unit (the
"value unit"): a ticket resolved, a proposal delivered, an invoice processed correctly. Every task
belongs to exactly one use case, through its task type.

The source of truth for these definitions is
docs/decisions/use_cases_and_value_rules.md at the repository root. The generator writes this
catalogue to use_cases.csv, which `sunstone example advance` puts in the database.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import pandas as pd

# A use case's other saving: money it saves directly, apart from staff time, against its
# comparison group (the same kind of work done without AI). Most use cases have none.
NO_OTHER_SAVINGS = "none"
PAYMENT_ERRORS_CAUGHT = "payment_errors_caught"  # invoice and expense checks: errors caught
REWORK_AVOIDED = "rework_avoided"  # code review: the rework of defects caught before release

# Outcomes measured against a no-AI group, and where their margin comes from.
RENEWAL_RATE = "renewal_rate"
WIN_RATE = "win_rate"
LEAD_TO_WON_DEAL_RATE = "lead_to_won_deal_rate"
ANNUAL_MARGIN_PER_CUSTOMER = "customer_subscriptions.annual_margin_usd"
MARGIN_PER_WON_DEAL = "sales_deals.deal_margin_usd"

# Use cases that feed the same outcome share its value as a credit group.
CUSTOMER_RENEWAL_GROUP = "customer_renewal"  # the two Support use cases, split equally
DEAL_WON_GROUP = "deal_won"  # lead qualification, proposals and follow-ups, split by Shapley


@dataclass(frozen=True)
class UseCase:
    use_case_id: str
    name: str
    division: str  # division ID
    project: str  # project ID
    ai_tool: str
    value_unit: str
    other_savings: str
    outcome_metric: str  # empty when the use case has no outcome value
    outcome_margin_source: str
    outcome_credit_group: str
    task_types: tuple[str, ...]


def _use_case(
    use_case_id: str,
    name: str,
    division: str,
    project: str,
    ai_tool: str,
    value_unit: str,
    other_savings: str,
    task_types: tuple[str, ...],
    outcome_metric: str = "",
    outcome_margin_source: str = "",
    outcome_credit_group: str = "",
) -> UseCase:
    return UseCase(
        use_case_id,
        name,
        division,
        project,
        ai_tool,
        value_unit,
        other_savings,
        outcome_metric,
        outcome_margin_source,
        outcome_credit_group,
        task_types,
    )


USE_CASES = (
    _use_case(
        "UC-SUPPORT-01",
        "Ticket reply drafting",
        "DIV-SUPPORT",
        "PRJ-SUPPORT-01",
        "Support reply assistant",
        "Ticket resolved",
        NO_OTHER_SAVINGS,
        ("Billing question", "Technical issue"),
        RENEWAL_RATE,
        ANNUAL_MARGIN_PER_CUSTOMER,
        CUSTOMER_RENEWAL_GROUP,
    ),
    _use_case(
        "UC-SUPPORT-02",
        "Onboarding preparation and summaries",
        "DIV-SUPPORT",
        "PRJ-SUPPORT-01",
        "Support reply assistant",
        "Onboarding completed",
        NO_OTHER_SAVINGS,
        ("Onboarding call",),
        RENEWAL_RATE,
        ANNUAL_MARGIN_PER_CUSTOMER,
        CUSTOMER_RENEWAL_GROUP,
    ),
    _use_case(
        "UC-SALES-01",
        "Proposal and quote drafting",
        "DIV-SALES",
        "PRJ-SALES-01",
        "Sales writing assistant",
        "Proposal or quote delivered",
        NO_OTHER_SAVINGS,
        ("Proposal drafted", "Price quote"),
        WIN_RATE,
        MARGIN_PER_WON_DEAL,
        DEAL_WON_GROUP,
    ),
    _use_case(
        "UC-SALES-02",
        "Prospect follow-up drafting",
        "DIV-SALES",
        "PRJ-SALES-01",
        "Sales writing assistant",
        "Follow-up sent",
        NO_OTHER_SAVINGS,
        ("Customer follow-up",),
        WIN_RATE,
        MARGIN_PER_WON_DEAL,
        DEAL_WON_GROUP,
    ),
    _use_case(
        "UC-MKT-01",
        "Campaign brief and content drafting",
        "DIV-MKT",
        "PRJ-SALES-01",
        "Content writing assistant",
        "Content asset published",
        NO_OTHER_SAVINGS,
        ("Campaign brief", "Content piece"),
    ),
    _use_case(
        "UC-MKT-02",
        "Lead scoring and summaries",
        "DIV-MKT",
        "PRJ-SALES-01",
        "Content writing assistant",
        "Qualified lead passed to Sales",
        NO_OTHER_SAVINGS,
        ("Lead qualification",),
        LEAD_TO_WON_DEAL_RATE,
        MARGIN_PER_WON_DEAL,
        DEAL_WON_GROUP,
    ),
    _use_case(
        "UC-ENG-01",
        "Code writing and editing",
        "DIV-ENG",
        "PRJ-ENG-01",
        "Coding assistant",
        "Code change shipped",
        NO_OTHER_SAVINGS,
        ("Bug fix", "New feature"),
    ),
    _use_case(
        "UC-ENG-02",
        "Code review",
        "DIV-ENG",
        "PRJ-ENG-01",
        "Coding assistant",
        "Code review completed",
        REWORK_AVOIDED,
        ("Code review",),
    ),
    _use_case(
        "UC-FIN-01",
        "Invoice and expense checking",
        "DIV-FINOPS",
        "PRJ-FINOPS-01",
        "Document review assistant",
        "Invoice or expense report processed correctly",
        PAYMENT_ERRORS_CAUGHT,
        ("Invoice processed", "Expense report review"),
    ),
    _use_case(
        "UC-FIN-02",
        "Account reconciliation matching",
        "DIV-FINOPS",
        "PRJ-FINOPS-01",
        "Document review assistant",
        "Account reconciled correctly",
        NO_OTHER_SAVINGS,
        ("Account reconciliation",),
    ),
)

USE_CASE_BY_ID = {use_case.use_case_id: use_case for use_case in USE_CASES}
USE_CASE_ID_BY_TASK_TYPE = {
    task_type: use_case.use_case_id for use_case in USE_CASES for task_type in use_case.task_types
}


def use_cases_table() -> pd.DataFrame:
    """The catalogue as the columns of use_cases.csv (task types are implied by tasks.csv)."""
    rows = [asdict(use_case) for use_case in USE_CASES]
    return pd.DataFrame(rows).drop(columns=["task_types"])


def use_case_ids_by_division() -> dict[str, list[str]]:
    """The use cases each division works on. An employee's AI seat is shared by these."""
    by_division: dict[str, list[str]] = {}
    for use_case in USE_CASES:
        by_division.setdefault(use_case.division, []).append(use_case.use_case_id)
    return by_division
