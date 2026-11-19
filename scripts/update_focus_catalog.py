"""Refresh the pinned FOCUS column catalog from official release archives.

Development tool only; ingestion never downloads a schema. Definitions are
derived from the CC BY 4.0 FOCUS specification (see the generated catalog).
"""

from __future__ import annotations

import io
import json
import re
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = ("1.0", "1.1", "1.2", "1.3", "1.4")


def section(text: str, heading: str) -> str:
    match = re.search(r"## " + re.escape(heading) + r"\s+([^\n]+)", text)
    if not match:
        raise ValueError(f"Missing {heading}")
    return match[1].strip()


def constraint(text: str, name: str) -> str:
    match = re.search(r"\|\s*" + name + r"\s*\|\s*([^|\n]+)", text)
    if not match:
        raise ValueError(f"Missing {name}")
    return match[1].strip()


def main() -> None:
    catalog = {
        "attribution": (
            "Derived from the FinOps Open Cost and Usage Specification, Joint Development "
            "Foundation Projects, LLC, CC BY 4.0. Column constraints abridged for ingestion; not "
            "a conformance certification."
        ),
        "license": "https://creativecommons.org/licenses/by/4.0/",
        "versions": {},
    }
    for version in VERSIONS:
        url = f"https://codeload.github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS_Spec/zip/refs/tags/v{version}"
        with urllib.request.urlopen(url, timeout=60) as response:
            archive = zipfile.ZipFile(io.BytesIO(response.read()))
        datasets: dict[str, dict] = {}
        schemas = {}
        for path in archive.namelist():
            relative = path.split("/", 1)[-1]
            if relative.startswith("specification/schemas/") and path.endswith(".json"):
                schemas[Path(path).stem] = json.loads(archive.read(path))
            if not path.endswith(".md"):
                continue
            if version in {"1.0", "1.1", "1.2"}:
                match = re.fullmatch(r"specification/columns/([^/]+)\.md", relative)
                dataset = "cost_and_usage"
            else:
                match = re.fullmatch(
                    r"specification/datasets/([^/]+)/columns/([^/]+)\.md", relative
                )
                dataset = match[1] if match else ""
            if not match:
                continue
            text = archive.read(path).decode("utf-8-sig")
            # 1.3 archives retain the old Markdown for reference, but these
            # columns are absent from that release's dataset definition.
            if re.search(r"## Deprecated \(version\)", text):
                continue
            name = section(text, "Column ID")
            column = {
                "type": constraint(text, "Data type"),
                "nullable": constraint(text, "Allows nulls").lower() == "true",
                "feature_level": constraint(text, "Feature level"),
            }
            allowed = re.search(
                r"^(?:## Allowed Values|Allowed values:)\s+(.*?)(?=\n## |\Z)",
                text,
                re.S | re.I | re.M,
            )
            if allowed:
                lines = [line for line in allowed[1].splitlines() if line.startswith("|")]
                headings = [cell.strip() for cell in lines[0].split("|")[1:-1]] if lines else []
                index = 1 if name == "ServiceSubcategory" else 0
                values = []
                if headings and (
                    headings[0] == "Value" or name in {"ServiceCategory", "ServiceSubcategory"}
                ):
                    for line in lines[2:]:
                        cells = [cell.strip().strip('`"') for cell in line.split("|")[1:-1]]
                        if (
                            len(cells) > index
                            and cells[index]
                            and not re.fullmatch(r"[:\- ]+", cells[index])
                        ):
                            values.append(cells[index])
                if values:
                    column["allowed_values"] = sorted(set(values))
            datasets.setdefault(dataset, {})[name] = column
        if not datasets.get("cost_and_usage"):
            raise ValueError(f"No cost columns found in {version}")
        catalog["versions"][version] = {
            "source": f"https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS_Spec/tree/v{version}",
            "datasets": {
                key: dict(sorted(value.items())) for key, value in sorted(datasets.items())
            },
            "json_schemas": schemas,
        }
        print(version, {key: len(value) for key, value in datasets.items()})
    output = ROOT / "src/sunstone/schemas/focus_catalog.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
