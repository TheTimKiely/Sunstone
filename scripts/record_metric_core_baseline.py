"""Record the dashboard calculations' figures for the example company, as a regression baseline.

Reads the committed synthetic example company in tests/data/example_company and writes every
figure the moved calculation modules produce (value_calculations.py and total_cost_of_ai.py)
to tests/data/metric_core_baseline.json. tests/test_metric_core_regression.py recomputes them
and requires exact equality, so moving the modules into the package cannot change a number.

Run once, from the repository root, before the modules move:

    python scripts/record_metric_core_baseline.py

Floats are written with repr, so they round-trip exactly.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "tests"))

from metric_core_baseline import (  # noqa: E402
    BASELINE_PATH,
    EXAMPLE_COMPANY_DIRECTORY,
    as_json_text,
    figures_of_example_company,
)

logger = logging.getLogger("record_metric_core_baseline")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    figures = figures_of_example_company()
    text = as_json_text(figures)
    BASELINE_PATH.write_text(text, encoding="utf-8", newline="\n")
    logger.info(
        "Wrote the baseline of %d figure groups from %s to %s (%d bytes).",
        len(figures),
        EXAMPLE_COMPANY_DIRECTORY,
        BASELINE_PATH,
        len(text.encode("utf-8")),
    )


if __name__ == "__main__":
    main()
