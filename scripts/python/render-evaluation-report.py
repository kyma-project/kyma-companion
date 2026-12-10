"""Render untrusted evaluation metrics with the renderer from this trusted checkout."""

import argparse
import json
import runpy
from pathlib import Path
from typing import Any

MAX_REPORT_BYTES = 10 * 1024 * 1024


def read_metrics(path: Path) -> dict[str, Any]:
    """Read bounded JSON data without following artifact symlinks or executing input files."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("Metrics input must be a regular file.")
    with path.open("rb") as stream:
        raw = stream.read(MAX_REPORT_BYTES + 1)
    if len(raw) > MAX_REPORT_BYTES:
        raise ValueError("Metrics input exceeds the size limit.")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Metrics input must be a JSON object.")
    if not isinstance(data.get("summary", {}), dict) or not isinstance(data.get("run", {}), dict):
        raise ValueError("Metrics summary and run must be JSON objects.")
    scenarios = data.get("scenarios", [])
    if not isinstance(scenarios, list) or not all(isinstance(item, dict) for item in scenarios):
        raise ValueError("Metrics scenarios must be a list of JSON objects.")
    return data


def render_report(input_dir: Path, output_dir: Path) -> None:
    """Publish only generated HTML, using code resolved relative to the trusted helper."""
    if input_dir.is_symlink() or not input_dir.is_dir():
        raise ValueError("Metrics input directory must be a regular directory.")
    report = read_metrics(input_dir / "metrics.json")
    baseline_path = input_dir / "baseline_metrics.json"
    baseline = read_metrics(baseline_path) if baseline_path.exists() or baseline_path.is_symlink() else {}
    renderer_path = Path(__file__).resolve().parents[2] / "tests/blackbox/scripts/render_metrics.py"
    renderer = runpy.run_path(str(renderer_path))
    html = renderer["build_html"](
        report,
        baseline,
        source_name="metrics.json",
        baseline_name="baseline_metrics.json" if baseline else "",
        chartjs_src=renderer["DEFAULT_CHARTJS_SRC"],
    )
    if output_dir.is_symlink() or (output_dir.exists() and any(output_dir.iterdir())):
        raise ValueError("Report output directory must be empty.")
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "index.html").write_text(html, encoding="utf-8")


def main() -> None:
    """Render validated artifact data from the caller's trusted checkout."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        render_report(args.input_dir, args.output_dir)
    except (ValueError, OSError, RecursionError) as error:
        raise SystemExit("Evaluation report input could not be rendered safely.") from error


if __name__ == "__main__":
    main()
