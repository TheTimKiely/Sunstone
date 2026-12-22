"""Monte Carlo for the straw-man risk-adjusted AI value model (worked example).
Logs inputs and outputs so every number in the doc can be traced."""

import logging

import numpy as np

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger("ai_value_sim")
rng = np.random.default_rng(42)
TRIALS = 100_000
TICKETS_PER_YEAR = 12_000
LOADED_RATE = 60.0
COST_PER_REOPEN = 30.0


def tri(low, mode, high):
    return rng.triangular(low, mode, high, TRIALS)


def loss_events(events):
    """Each event: (annual probability, (low, likely, high) dollar impact)."""
    total = np.zeros(TRIALS)
    for prob, (lo, md, hi) in events:
        happened = rng.random(TRIALS) < prob
        total += happened * tri(lo, md, hi)
    return total


def simulate(name, hours_ai, reopen_ai, usage_per_ticket, fixed_per_year, one_time, events):
    hours_holdout = tri(0.65, 0.75, 0.85)
    reopen_holdout = tri(0.07, 0.08, 0.09)
    redeploy = tri(0.30, 0.60, 0.80)
    labor_saved = (hours_holdout - hours_ai) * LOADED_RATE * redeploy
    rework_saved = (reopen_holdout - reopen_ai) * COST_PER_REOPEN
    per_ticket = labor_saved + rework_saved - usage_per_ticket
    net_before_risk = TICKETS_PER_YEAR * per_ticket - fixed_per_year - one_time / 3
    expected_loss = loss_events(events)
    risk_adjusted = net_before_risk - expected_loss
    p1, p10, p50, p90 = np.percentile(risk_adjusted, [1, 10, 50, 90])
    result = dict(
        name=name,
        mean_before_risk=net_before_risk.mean(),
        mean_loss=expected_loss.mean(),
        mean_risk_adjusted=risk_adjusted.mean(),
        p1=p1,
        p10=p10,
        p50=p50,
        p90=p90,
        p_negative=(risk_adjusted < 0).mean(),
    )
    log.info(
        "%s: %s", name, {k: round(v, 3) if isinstance(v, float) else v for k, v in result.items()}
    )
    return result


def run(data_breach_impact, label):
    log.info("Scenario %s: data-exposure impact range %s", label, data_breach_impact)
    proprietary = simulate(
        "Proprietary hosted model",
        hours_ai=tri(0.35, 0.45, 0.60),
        reopen_ai=tri(0.04, 0.06, 0.08),
        usage_per_ticket=tri(0.03, 0.05, 0.10),
        fixed_per_year=960 + 3_000,
        one_time=10_000,
        events=[
            (0.02, data_breach_impact),
            (0.30, (4_000, 8_000, 15_000)),
            (0.20, (2_000, 5_000, 10_000)),
            (0.50, (500, 1_000, 2_000)),
            (0.05, (20_000, 50_000, 100_000)),
        ],
    )
    local = simulate(
        "Small local model",
        hours_ai=tri(0.40, 0.50, 0.65),
        reopen_ai=tri(0.05, 0.07, 0.09),
        usage_per_ticket=tri(0.005, 0.01, 0.02),
        fixed_per_year=15_000,
        one_time=25_000,
        events=[
            (0.005, data_breach_impact),
            (0.03, (20_000, 40_000, 80_000)),
            (0.20, (1_000, 3_000, 6_000)),
            (0.15, (10_000, 20_000, 40_000)),
            (0.25, (5_000, 10_000, 20_000)),
            (0.01, (20_000, 50_000, 100_000)),
        ],
    )
    return proprietary, local


if __name__ == "__main__":
    run((100_000, 250_000, 500_000), "ordinary customer data")
    run((2_000_000, 5_000_000, 10_000_000), "regulated data")
