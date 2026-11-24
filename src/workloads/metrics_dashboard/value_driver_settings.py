"""Every range and base rate behind the synthetic AI effects, in one place (decision 7).

The generator does not assign a value level to a use case. It draws each use case's value drivers
at random from the ranges below, builds the data, and lets the value follow from the drivers. It
then measures each use case's headline return per dollar of AI cost, and if the four levels
(great, medium, low, negative) do not each appear at least twice in different divisions, it tries
the next seed. The seed used is recorded in data/generation_summary.json.

All of this is synthetic: the dashboard labels its data "Synthetic: effects assigned at random."
"""

from __future__ import annotations

# --------------------------------------------------------------------------
# Seeds
# --------------------------------------------------------------------------
FIRST_RANDOM_SEED = 20261117  # the generator tries this seed first, then the next one up
MAXIMUM_SEEDS_TRIED = 500  # stop with an error rather than search for ever

# --------------------------------------------------------------------------
# No-AI groups
# --------------------------------------------------------------------------
# Share of AI-period tasks (within each task type and month) and of customers given no AI.
NO_AI_SHARE = 0.20
# Share of opportunities given no AI, separately for each of the three "deal won" use cases.
# 50%, not 20%, so each of the eight on/off combinations holds about an eighth of the deals
# (resolution 1 in docs/decisions/use_cases_and_value_rules.md).
DEAL_WON_NO_AI_SHARE = 0.50

# --------------------------------------------------------------------------
# Value drivers, drawn once per use case, uniformly between the two numbers
# --------------------------------------------------------------------------
DRIVER_RANGES = {
    # Share of AI-supported tasks on which the employee actually used AI.
    "adoption_rate": (0.60, 0.98),
    # Share of AI output good enough to use. Unusable output is regenerated, which adds requests.
    "usable_output_share": (0.35, 0.95),
    # Time spent checking AI output, as a share of the task's typical hands-on time.
    # It is converted to minutes per unit and recorded as review_minutes_per_unit.
    "review_share_of_task_time": (0.05, 0.45),
    # Rework rate with AI divided by the rework rate without AI.
    "rework_rate_ratio": (0.5, 2.5),
    # AI usage cost per unit, as a share of the labor cost the AI is expected to save per unit.
    # Drawn on a log scale, because it spans more than ten times its lowest value.
    "token_cost_share_of_labor_saved": (0.10, 1.50),
    # Share of saved hours that became money (less overtime, fewer contractor hours, a hire
    # not needed). The rest of the saved time was absorbed into other work.
    "realization_rate": (0.20, 0.90),
    # Base rate the prompt does not name: the share of a task's hands-on time that usable AI
    # output replaces. Without it, "hours saved" is not defined.
    "replaceable_time_share": (0.30, 0.75),
}
LOG_SCALE_DRIVERS = {"token_cost_share_of_labor_saved"}

# Base rate the prompt does not name: the change in the outcome probability (renewal or deal
# won) when a use case's AI is on. It can be negative, for example when AI-drafted messages put
# customers off.
OUTCOME_LIFT_RANGE = (-0.04, 0.10)

# Change in the share of defects a code review catches when the reviewer uses AI.
DEFECT_CATCH_RATE_LIFT_RANGE = (-0.10, 0.35)
# Change in the share of payment errors an invoice or expense check catches with AI.
PAYMENT_ERROR_CATCH_RATE_LIFT_RANGE = (-0.10, 0.40)

# --------------------------------------------------------------------------
# Trends over the six AI months (decision 7)
# --------------------------------------------------------------------------
# One use case, picked at random, improves: its adoption rate is multiplied by these, month by month.
IMPROVING_ADOPTION_MULTIPLIERS = (0.45, 0.56, 0.67, 0.78, 0.89, 1.00)
# Another declines: its rework rate ratio is multiplied by these, month by month.
DECLINING_REWORK_MULTIPLIERS = (1.0, 1.3, 1.6, 1.9, 2.2, 2.5)

# --------------------------------------------------------------------------
# Base rates without AI
# --------------------------------------------------------------------------
# Share of tasks sent back for rework, by use case.
REWORK_RATE_WITHOUT_AI = {
    "UC-SUPPORT-01": 0.08,
    "UC-SUPPORT-02": 0.08,
    "UC-SALES-01": 0.10,
    "UC-SALES-02": 0.08,
    "UC-MKT-01": 0.12,
    "UC-MKT-02": 0.06,
    "UC-ENG-01": 0.12,
    "UC-ENG-02": 0.05,
    "UC-FIN-01": 0.06,
    "UC-FIN-02": 0.07,
}
# A rework record takes this share of the original task's hands-on time.
REWORK_HOURS_SHARE = 0.35
# Rework is done this many days after the original task finished (inclusive range).
REWORK_DELAY_DAYS = (1, 20)
# Share of tasks abandoned before producing a unit, for every use case.
ABANDONED_SHARE = 0.02
# Requests per AI-supported task when every output is usable, before regeneration.
USABLE_REQUESTS_PER_TASK = 2.0

# Leads and deals: about 45 leads a month, two-thirds qualified, giving about 30 deals a month.
LEADS_PER_MONTH = 45
LEAD_QUALIFICATION_RATE = 0.67
WIN_RATE_WITHOUT_AI = 0.30
# Customers renewing when their support had no AI.
RENEWAL_RATE_WITHOUT_AI = 0.84

# A bug fix or new feature ships this many days after it is finished (inclusive range).
SHIP_DELAY_DAYS = (0, 10)

# Defects found by or after code review.
DEFECTS_PER_REVIEW_MEAN = 0.6
DEFECT_CATCH_RATE_WITHOUT_AI = 0.50
REWORK_HOURS_PER_MISSED_DEFECT_MEDIAN = 6.0  # hours to fix a defect found after release

# Payment errors in invoices and expense reports.
PAYMENT_ERRORS_PER_CHECK_MEAN = 0.04
PAYMENT_ERROR_AMOUNT_MEDIAN_USD = 600.0
PAYMENT_ERROR_CATCH_RATE_WITHOUT_AI = 0.45

# What an outside agency would charge for each kind of content asset (UC-MKT-01's headline value).
AGENCY_PRICE_USD = {"Campaign brief": 1800.0, "Content piece": 1200.0}

# Average realized saved hours a month above which Customer Support no longer needs its planned
# third hire.
AVOIDED_HIRE_HOURS_PER_MONTH = 60.0
