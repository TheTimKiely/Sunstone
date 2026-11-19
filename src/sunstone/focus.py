from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def focus_converter_path() -> str | None:
    return shutil.which("focus-converter")


def convert_to_focus(
    provider: str,
    data_path: Path,
    export_path: Path,
    data_format: str,
    parquet_data_format: str | None = None,
) -> None:
    executable = focus_converter_path()
    if not executable:
        raise RuntimeError(
            "Official FinOps Foundation `focus-converter` is not installed. "
            "Install Sunstone's optional FOCUS dependency with `pip install -e '.[focus]'`."
        )
    command = [
        executable,
        "convert",
        "--provider",
        provider,
        "--data-path",
        str(data_path),
        "--data-format",
        data_format,
        "--export-path",
        str(export_path),
    ]
    if parquet_data_format:
        command.extend(["--parquet-data-format", parquet_data_format])
    subprocess.run(command, check=True)
