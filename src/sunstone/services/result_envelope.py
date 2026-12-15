"""Building the response envelope the same way for every service."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel

from sunstone.data_access.data_snapshot import DataSnapshot
from sunstone.metric_core.results import (
    Assumption,
    CostBasis,
    EvidenceGrade,
    Period,
    SunstoneResult,
    ValueStatus,
    source_line,
)
from sunstone.services.everyday_names import NameChoice, NameOptions, name_choice
from sunstone.services.lineage import LINEAGE
from sunstone.services.next_steps import NameChoiceFacts, ResultFacts, next_steps_for
from sunstone.services.result_ids import result_id_for


def result_of(
    service: str,
    *,
    inputs: Mapping[str, Any],
    snapshot: DataSnapshot,
    answer: BaseModel,
    unit: str,
    period: Period | None,
    facts: ResultFacts,
    cost_basis: CostBasis | None = None,
    evidence_grade: EvidenceGrade | None = None,
    value_status: ValueStatus | None = None,
    assumptions: Iterable[Assumption] = (),
    caveats: Iterable[str] = (),
) -> SunstoneResult[Any]:
    """The envelope: result ID from the service, its resolved inputs and the data snapshot;
    as_of from the kinds of data the service reads (every kind, when it names none); next
    steps from the rules, given what the result shows."""
    result_id = result_id_for(service, inputs, snapshot.version)
    kinds = LINEAGE[service].data_kinds or tuple(loads.kind for loads in snapshot.loads)
    as_of = snapshot.last_loaded_at(kinds)
    # Parametrized with the answer's own class, so the envelope validates and serializes it.
    return SunstoneResult[type(answer)](
        result_id=result_id,
        source=source_line(
            service,
            result_id,
            period=period,
            as_of=as_of,
            cost_basis=cost_basis,
            evidence_grade=evidence_grade,
            value_status=value_status,
        ),
        answer=answer,
        unit=unit,
        period=period,
        as_of=as_of,
        cost_basis=cost_basis,
        evidence_grade=evidence_grade,
        value_status=value_status,
        assumptions=list(assumptions),
        caveats=list(caveats),
        next_steps=next_steps_for(dataclasses.replace(facts, result_id=result_id)),
    )


def did_you_mean_result(
    service: str,
    *,
    query: str,
    options: NameOptions,
    input_name: str,
    other_inputs: Mapping[str, str | None],
    snapshot_version: str,
    team_names: dict[str, str] | None = None,
) -> SunstoneResult[NameChoice]:
    """The answer when a name fits several things: the options, each offered as a next step
    that asks the same question again with that name."""
    kept_inputs = {name: value for name, value in other_inputs.items() if value is not None}
    facts = ResultFacts(
        service=service,
        name_choice=NameChoiceFacts(
            input_name=input_name,
            options=tuple(option.name for option in options.options),
            other_inputs=tuple(sorted(kept_inputs.items())),
        ),
    )
    result_id = result_id_for(
        service, {**kept_inputs, input_name: query, "did_you_mean": True}, snapshot_version
    )
    return SunstoneResult[NameChoice](
        result_id=result_id,
        source=source_line(service, result_id),
        answer=name_choice(options, team_names),
        unit="options",
        period=None,
        as_of=None,
        caveats=[f"{query!r} fits more than one {options.kind.value}; nothing was calculated."],
        next_steps=next_steps_for(dataclasses.replace(facts, result_id=result_id)),
    )
