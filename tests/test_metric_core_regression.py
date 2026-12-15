"""The dashboard's calculations give exactly the figures recorded before they moved.

tests/data/metric_core_baseline.json was written by scripts/record_metric_core_baseline.py from
the calculation modules as they were in src/workloads/metrics_dashboard/, before they moved into
the package as the metric core. Equal JSON text means every float is equal to the last bit. The
example company is synthetic.
"""

from __future__ import annotations

from metric_core_baseline import BASELINE_PATH, as_json_text, figures_of_example_company


def test_the_dashboard_calculations_give_the_recorded_figures() -> None:
    recorded = BASELINE_PATH.read_text(encoding="utf-8")

    recomputed = as_json_text(figures_of_example_company())

    assert recomputed == recorded
