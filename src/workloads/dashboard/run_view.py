"""A read-only execution inspector for recorded GCP document workloads."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pandas as pd
import streamlit as st

# Also support `streamlit run /absolute/path/to/app.py` without an editable install.
SRC_ROOT = Path(__file__).resolve().parents[2]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from workloads.dashboard import data as run_data  # noqa: E402 - imported after the setup above, on purpose
from workloads.dashboard.data import (  # noqa: E402 - imported after the setup above, on purpose
    console_links,
    load_run,
    metrics,
    read_artifact,
)
from workloads.dashboard.data_labels import APPLICATION_USAGE, data_label, latest  # noqa: E402 - imported after the setup above, on purpose

STAGES = [
    ("input_upload", "Upload", "Cloud Storage"),
    ("input_download", "Download", "Cloud Storage"),
    ("gemini", "Analyze", "Vertex AI"),
    ("result_upload", "Save response", "Cloud Storage"),
    ("pubsub", "Publish", "Pub/Sub"),
    ("bigquery_load", "Load rows", "BigQuery"),
    ("bigquery_query", "Verify", "BigQuery"),
]
STATUS_COLORS: dict[str, Literal["green", "red", "orange", "gray"]] = {
    "complete": "green",
    "failed": "red",
    "running": "orange",
}


def mapping(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def records(value: Any) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def number(value: Any) -> str:
    return "—" if value is None else f"{value:,.0f}"


def duration(value: Any) -> str:
    if value is None:
        return "Not recorded"
    return f"{value / 1000:,.2f} s" if value >= 1000 else f"{value:,.1f} ms"


def byte_count(value: Any) -> str:
    if value is None:
        return "—"
    return f"{value / 1024:,.1f} KiB" if value >= 1024 else f"{value:,} B"


def timestamp(value: Any) -> str:
    if not value:
        return "Not recorded"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (
            parsed.astimezone(UTC).strftime("%b %d, %H:%M:%S UTC") if parsed.tzinfo else str(value)
        )
    except ValueError:
        return str(value)


def artifact(directory: Path, refs: dict, key: str, *, as_json: bool = False):
    reference = refs.get(key)
    if not reference:
        return None
    try:
        text = read_artifact(directory, reference).decode("utf-8-sig")
        return json.loads(text) if as_json else text
    except (OSError, ValueError, UnicodeError) as exc:
        st.warning(f"Cannot read {key} snapshot: {exc}")
        return None


def show_payload(value: Any, *, json_data: bool = False, height: int = 220) -> None:
    if value is None:
        st.caption("Not recorded in this run.")
    else:
        st.code(
            json.dumps(value, indent=2, ensure_ascii=False) if json_data else str(value),
            language="json" if json_data else None,
            wrap_lines=True,
            height=height,
        )


def stage_rows(manifest: dict, event: dict) -> list[dict]:
    recorded = {
        item.get("name"): item
        for item in [*records(event.get("stages")), *records(manifest.get("stages"))]
    }
    return [
        {
            "Step": label,
            "Service": service,
            "Status": recorded.get(name, {}).get("status", "not recorded"),
            "Started": recorded.get(name, {}).get("started_at"),
            "Completed": recorded.get(name, {}).get("completed_at"),
            "Duration (ms)": recorded.get(name, {}).get("duration_ms"),
            "Error": recorded.get(name, {}).get("error"),
        }
        for name, label, service in STAGES
    ]


def render_flow(manifest: dict, event: dict) -> list[dict]:
    rows = stage_rows(manifest, event)
    grid = st.grid(4, min_column_width=165, gap="xsmall")
    for i, row in enumerate(rows, 1):
        with grid.cell():
            with st.container(border=True, height="stretch"):
                st.caption(f"{i:02d} / {row['Service']}")
                st.markdown(f"**{row['Step']}**")
                st.badge(row["Status"], color=STATUS_COLORS.get(row["Status"], "gray"))
                st.caption(duration(row["Duration (ms)"]))
    return rows


def display_task(directory: Path, manifest: dict, event: dict) -> None:
    refs = mapping(event.get("artifacts"))
    identity = event.get("request_id") or event.get("document_id", "unknown")
    token_key = str(directory.resolve()) + ":" + str(identity)
    obj = mapping(event.get("input_object"))
    with st.container(horizontal=True):
        if event.get("status"):
            st.badge("Task " + event["status"], color=STATUS_COLORS.get(event["status"], "gray"))
        st.badge(
            "Mock document" if event.get("synthetic_input") else "User document", color="blue"
        )
        st.caption(event.get("source_filename") or event.get("document_id", "Document"))
        st.caption(f"Response ID: {event.get('response_id') or 'Not returned'}")
    timeline = render_flow(manifest, event)

    left, right = st.columns(2, gap="medium")
    with left:
        with st.container(border=True):
            st.subheader("Document", anchor=False)
            st.caption("Captured upload content · UTF-8")
            source = artifact(directory, refs, "input")
            fetched = st.session_state.get("gcs:" + token_key)
            show_payload(source if source is not None else (fetched or {}).get("text"))
            st.code(obj.get("uri") or "Storage URI not recorded", language=None, wrap_lines=True)
            st.caption(
                f"Generation: {obj.get('generation', 'Not recorded')} · Uploaded: "
                f"{byte_count(obj.get('bytes'))} · Downloaded: "
                f"{byte_count(obj.get('downloaded_bytes'))}"
            )
            if obj.get("sha256"):
                st.caption("Uploaded SHA-256")
                st.code(obj["sha256"], language=None)
            if obj.get("uri") and st.button(
                "Read stored document",
                key="read-gcs:" + token_key,
                icon=":material/cloud_download:",
            ):
                try:
                    with st.spinner("Reading the recorded object generation…"):
                        st.session_state["gcs:" + token_key] = run_data.fetch_gcs_object(
                            obj["uri"], obj.get("generation")
                        )
                        st.session_state["gcs:" + token_key]["fetched_at"] = datetime.now(
                            UTC
                        ).isoformat()
                    st.rerun()
                except Exception as exc:  # noqa: BLE001 - shown to the person viewing the dashboard
                    st.session_state.pop("gcs:" + token_key, None)
                    fetched = None
                    st.error(str(exc), title="Cloud Storage read failed")
            if fetched:
                st.caption(f"Cached cloud read: {timestamp(fetched.get('fetched_at'))}")
                sha256_status = (
                    "matches"
                    if fetched["sha256"] == obj.get("sha256")
                    else "differs or was not recorded"
                )
                st.caption(
                    f"Read from GCP: {byte_count(fetched['bytes'])} · SHA-256 {sha256_status}"
                )
            st.caption("Cloud reads occur only when requested; refresh reads local records.")
    with right:
        with st.container(border=True):
            st.subheader("Gemini response", anchor=False)
            model_name = event.get("model", manifest.get("model", "Unknown model"))
            model_location = event.get(
                "vertex_location", manifest.get("vertex_location", "Unknown location")
            )
            st.caption(f"{model_name} · {model_location}")
            response_text = event.get("response_text")
            try:
                parsed = json.loads(response_text) if response_text else None
            except (ValueError, TypeError):
                parsed = None
            show_payload(
                parsed if parsed is not None else response_text, json_data=parsed is not None
            )
            with st.container(horizontal=True):
                st.metric("Input tokens", number(event.get("input_tokens")))
                st.metric("Output tokens", number(event.get("output_tokens")))
                st.metric("Model latency", duration(event.get("latency_ms")))
            st.caption(
                f"Model version: {event.get('model_version') or 'Not returned'} · Finish reason: "
                f"{', '.join(event.get('finish_reasons', [])) or 'Not returned'}"
            )
            if event.get("error_code") and event.get("inference_attempted") is False:
                st.error(
                    str(event["error_code"]), title="Document processing failed before inference"
                )
            elif event.get("error_code") and not event.get("successful"):
                st.error(str(event["error_code"]), title="Model attempt failed")
            elif event.get("error_code"):
                st.warning(
                    f"The model returned successfully; a later processing step failed ({event['error_code']})."
                )
            if event.get("provider_usage"):
                st.json(event["provider_usage"], expanded=True)

    with st.container(border=True):
        st.subheader("Request sent to Gemini", anchor=False)
        request = artifact(directory, refs, "gemini_request", as_json=True)
        st.caption(
            "Application request snapshot, including the full prompt and generation settings."
        )
        show_payload(request, json_data=True, height=240)
        st.caption(
            f"Prompt UTF-8: {byte_count(event.get('prompt_utf8_bytes'))} · Application JSON "
            f"snapshot: {byte_count(event.get('request_payload_bytes'))}. These are not "
            f"TLS/network byte measurements."
        )

    with st.container(border=True):
        st.subheader("Operation timeline", anchor=False)
        st.caption(
            "Recorded UTC timestamps and client-observed durations. BigQuery stages apply to the entire run."
        )
        st.dataframe(
            pd.DataFrame(timeline),
            hide_index=True,
            alt="Recorded upload, download, inference, publishing, and BigQuery operations",
        )
        downloaded = artifact(directory, refs, "downloaded")
        if downloaded is not None:
            with st.expander("Downloaded content and raw model response"):
                st.markdown("**Bytes downloaded from Cloud Storage, decoded as UTF-8**")
                show_payload(downloaded)
                show_payload(
                    artifact(directory, refs, "gemini_response", as_json=True), json_data=True
                )

    with st.container(border=True):
        st.subheader("Result delivery", anchor=False)
        delivery = artifact(directory, refs, "pubsub_payload", as_json=True)
        st.caption(f"Message ID: {event.get('pubsub_message_id') or 'Not recorded'}")
        if event.get("pubsub_topic"):
            st.code(event["pubsub_topic"], language=None)
        if event.get("result_object_uri"):
            st.code(event["result_object_uri"], language=None)
        show_payload(delivery, json_data=True, height=160)


def display_bigquery(directory: Path, manifest: dict) -> None:
    with st.container(border=True):
        st.subheader("BigQuery destination and data", anchor=False)
        st.code(
            manifest.get("bigquery_table") or "Destination table not recorded",
            language=None,
            wrap_lines=True,
        )
        if manifest.get("bigquery_jobs"):
            jobs = [
                {
                    **job,
                    "cache_hit": "Not recorded"
                    if job.get("cache_hit") is None
                    else "Yes"
                    if job["cache_hit"]
                    else "No",
                }
                for job in records(manifest["bigquery_jobs"])
            ]
            st.dataframe(jobs, hide_index=True, alt="Recorded BigQuery load and verification jobs")
        refs = mapping(manifest.get("artifacts"))
        submitted = artifact(directory, refs, "bigquery_submitted_rows", as_json=True)
        st.markdown("**Submitted rows**")
        if submitted is not None:
            st.dataframe(
                submitted,
                hide_index=True,
                alt="Actual rows submitted to the workload BigQuery table",
            )
        else:
            st.caption(
                "Not recorded in this run. The manifest verification below contains the returned "
                "aggregate values, when available."
            )
        if manifest.get("verification"):
            st.markdown("**Recorded verification result**")
            st.json(manifest["verification"], expanded=True)
        cache_key = "bq:" + str(directory.resolve())
        if manifest.get("bigquery_table"):
            if st.button(
                "Read this run from BigQuery", key="read-" + cache_key, icon=":material/database:"
            ):
                try:
                    with st.spinner("Reading this run's rows from BigQuery…"):
                        st.session_state[cache_key] = run_data.fetch_bigquery_rows(manifest)
                        st.session_state[cache_key]["fetched_at"] = datetime.now(UTC).isoformat()
                except Exception as exc:  # noqa: BLE001 - shown to the person viewing the dashboard
                    st.session_state.pop(cache_key, None)
                    st.error(str(exc), title="BigQuery read failed")
            st.caption(
                "Explicit read only · at most 100 rows · 10 MiB query cap · no model execution"
            )
        actual = st.session_state.get(cache_key)
        if actual:
            st.markdown("**Rows read back from BigQuery**")
            st.caption(f"Cached cloud read: {timestamp(actual.get('fetched_at'))}")
            st.dataframe(
                actual["rows"], hide_index=True, alt="Live BigQuery rows filtered to this run"
            )
            st.caption(
                f"Read job: {actual['job_id']} · Billed scan bytes: {byte_count(actual.get('total_bytes_billed'))}"
            )
        st.caption(
            "Provider costs and import provenance are available in the Billing and Usage views. "
            "Project/month charges have not been allocated to individual runs."
        )


def render_run(directory: Path) -> None:
    snapshot = load_run(directory)
    if snapshot.error:
        st.warning(snapshot.error, title="Run record unavailable")
        return
    manifest = snapshot.manifest
    try:
        saved_at = datetime.fromtimestamp((directory / "manifest.json").stat().st_mtime, UTC)
    except OSError:
        saved_at = None
    data_label(
        APPLICATION_USAGE,
        description="Local workload execution evidence: requests, model measurements and processing steps.",
        activity_at=latest(
            records(manifest.get("requests")), "inference_started_at", "started_at"
        ),
        pulled_at=saved_at,
        pulled_label="Last saved",
    )
    measured = metrics(manifest)
    with st.container(horizontal=True, vertical_alignment="center"):
        st.badge(snapshot.status, color=STATUS_COLORS.get(snapshot.status, "gray"))
        st.caption(f"Started {timestamp(manifest.get('started_at'))}")
        st.caption(f"Finished {timestamp(manifest.get('finished_at'))}")
    st.subheader(snapshot.run_id, anchor=False)
    st.caption(
        f"Project: {manifest.get('project', 'Not recorded')}  ·  Model: "
        f"{manifest.get('model', 'Not recorded')}  ·  Endpoint: "
        f"{manifest.get('vertex_location', 'Not recorded')}"
    )
    st.caption(
        f"Documents recorded: {measured['task_count']} · Requested: "
        f"{mapping(manifest.get('limits')).get('documents', 'Not recorded')} · Model attempts: "
        f"{measured['inference_attempts']}"
    )
    if manifest.get("error"):
        error = str(manifest["error"])
        st.error(error if len(error) <= 500 else error[:500] + "…", title="Run failed")
        if len(error) > 500:
            with st.expander("Full failure details"):
                st.code(error, language=None, wrap_lines=True)
    if not isinstance(manifest.get("schema_version"), int) or manifest["schema_version"] < 2:
        st.info(
            "This earlier run has no detailed operation timestamps or request snapshots. Existing "
            "measurements are shown; missing details are marked Not recorded."
        )
    with st.grid(3, min_column_width=210, gap="small"):
        for label, value in (
            (
                "Model successes",
                f"{measured['successful_calls']} / {measured['inference_attempts']}",
            ),
            ("Input tokens", number(measured["input_tokens"])),
            ("Output tokens", number(measured["output_tokens"])),
            ("Mean model latency", duration(measured["avg_latency_ms"])),
            ("Uploaded", byte_count(measured["uploaded_bytes"])),
            ("Downloaded", byte_count(measured["downloaded_bytes"])),
        ):
            st.metric(label, value, border=True, height="stretch")
    if measured["input_tokens_unknown"] or measured["output_tokens_unknown"]:
        st.caption(
            f"Token totals sum known observations only; input unknown for "
            f"{measured['input_tokens_unknown']} attempt(s), output unknown for "
            f"{measured['output_tokens_unknown']} attempt(s)."
        )

    events = [event for event in manifest.get("requests", []) if isinstance(event, dict)]
    st.subheader("Tasks and processing flow", anchor=False)
    if events:
        task_rows = [
            {
                "Document": event.get("document_id"),
                "Source": event.get("source_filename") or "Built-in document",
                "Task status": event.get("status") or "Not recorded",
                "Model outcome": "Success"
                if event.get("successful")
                else event.get("error_code") or "Pending / not recorded",
                "Input tokens": event.get("input_tokens"),
                "Output tokens": event.get("output_tokens"),
                "Latency (ms)": event.get("latency_ms"),
                "Response ID": event.get("response_id"),
            }
            for event in events
        ]
        if len(events) > 1:
            st.dataframe(
                pd.DataFrame(task_rows),
                hide_index=True,
                alt="Document tasks and observed model outcomes",
            )
        identities = [
            str(event.get("document_id") or event.get("request_id") or i)
            for i, event in enumerate(events)
        ]
        if len(events) == 1:
            choice = identities[0]
        elif len(events) <= 5:
            choice = st.segmented_control(
                "Inspect document",
                identities,
                default=identities[0],
                key="task:" + str(directory.resolve()),
            )
        else:
            choice = st.selectbox(
                "Inspect document", identities, key="task:" + str(directory.resolve())
            )
        event = events[identities.index(choice)] if choice in identities else events[0]
        display_task(directory, manifest, event)
    else:
        st.info(
            "No task records have been captured yet. Resource setup may still be running or may "
            "have failed before document processing."
        )
        render_flow(manifest, {})
    display_bigquery(directory, manifest)
    with st.container(horizontal=True):
        for label, url in console_links(manifest).items():
            st.link_button(label, url, icon=":material/open_in_new:")
        st.download_button(
            "Download run manifest",
            json.dumps(manifest, indent=2),
            file_name=f"{snapshot.run_id}-manifest.json",
            mime="application/json",
            icon=":material/download:",
        )
    with st.expander("Complete run record"):
        st.json(manifest, expanded=2)
