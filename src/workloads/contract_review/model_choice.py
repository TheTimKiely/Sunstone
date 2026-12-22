"""The choice of a model to read a contract with."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import streamlit as st

from sunstone.extraction_models import DraftingModel, ModelHost
from sunstone.structured_answers import DEFAULT_MODEL

WHERE_IT_RUNS = {ModelHost.CLAUDE_API: "Claude API", ModelHost.OLLAMA: "your Ollama server"}


def choose_model(
    models: Sequence[DraftingModel],
    *,
    key: str,
    disabled: bool,
    where_it_runs: Mapping[ModelHost, str] = WHERE_IT_RUNS,
) -> DraftingModel:
    """A list of the models, each with where it runs. It starts at the model that
    `sunstone contract extract` uses, when that is one of them."""
    by_name = {model.name: model for model in models}
    names = list(by_name)
    return by_name[
        st.selectbox(
            "Model",
            names,
            index=names.index(DEFAULT_MODEL) if DEFAULT_MODEL in by_name else 0,
            format_func=lambda name: f"{name} ({where_it_runs[by_name[name].host]})",
            key=key,
            disabled=disabled,
        )
    ]
