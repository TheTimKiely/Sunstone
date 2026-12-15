"""Result IDs: deterministic, and decodable without stored state.

A result ID has four parts joined by "~":

    <service>~<inputs>~<data snapshot>~<check>

inputs is the service's resolved inputs as canonical JSON (sorted keys, no spaces), encoded
base64url without padding. check is the first 12 hex characters of SHA-256 over the other
three parts. The same service, inputs and data snapshot always give the same ID, and
trace_result can decode an ID back into its service, inputs and snapshot, and tell from the
check whether it was changed, so nothing needs to be stored: it suits stateless hosting.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sunstone.services.input_errors import InputNotUnderstoodError

SEPARATOR = "~"
CHECK_LENGTH = 12
# The snapshot part of the ID of an answer that reads no loaded data, only Sunstone's own
# reference files (the paths, the metric catalog, the glossary).
REFERENCE_SNAPSHOT = "reference"


@dataclass(frozen=True)
class DecodedResultId:
    service: str
    inputs: dict[str, Any]
    snapshot_version: str


def canonical_json(inputs: Mapping[str, Any]) -> str:
    """The inputs as JSON with sorted keys and no spaces: one text per set of inputs."""
    return json.dumps(inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _check(service: str, encoded_inputs: str, snapshot_version: str) -> str:
    text = SEPARATOR.join([service, encoded_inputs, snapshot_version])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:CHECK_LENGTH]


def result_id_for(service: str, inputs: Mapping[str, Any], snapshot_version: str) -> str:
    """The ID of a service's result for these resolved inputs and this data snapshot.

    inputs must be JSON values (text, numbers, true/false, null, lists, objects): resolve
    periods to dates and names to IDs first, so "last month" and "2026-11" give the same ID.
    """
    encoded = (
        base64.urlsafe_b64encode(canonical_json(inputs).encode("utf-8"))
        .decode("ascii")
        .rstrip("=")
    )
    return SEPARATOR.join(
        [service, encoded, snapshot_version, _check(service, encoded, snapshot_version)]
    )


EXAMPLE = "summarize_spend~eyJwZXJpb2QiOiIyMDI2LTExIn0~3f2a9c1b7d4e~0a1b2c3d4e5f"


def decode_result_id(result_id: str) -> DecodedResultId:
    """The service, inputs and snapshot a result ID names. InputNotUnderstoodError if it is not a
    Sunstone result ID or was changed."""
    parts = result_id.strip().split(SEPARATOR)
    if len(parts) != 4:
        raise InputNotUnderstoodError(
            f"{result_id!r} is not a Sunstone result ID. Copy the result_id field of an "
            f"answer exactly; it has four parts joined by '~', such as {EXAMPLE}."
        )
    service, encoded, snapshot_version, check = parts
    if _check(service, encoded, snapshot_version) != check:
        raise InputNotUnderstoodError(
            f"The result ID {result_id!r} does not match its own check: part of it was changed "
            "or cut off. Copy the result_id field of an answer exactly."
        )
    try:
        padded = encoded + "=" * (-len(encoded) % 4)
        inputs = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as err:
        raise InputNotUnderstoodError(
            f"The inputs part of result ID {result_id!r} cannot be read."
        ) from err
    return DecodedResultId(service=service, inputs=inputs, snapshot_version=snapshot_version)
