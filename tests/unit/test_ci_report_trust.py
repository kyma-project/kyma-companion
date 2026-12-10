"""Regression coverage for immutable PR inputs and trusted evaluation rendering."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "scripts/python/render-evaluation-report.py"


def workflow(name):
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())


@pytest.fixture
def report_helper():
    spec = importlib.util.spec_from_file_location("trusted_report", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "caller, job, image",
    [
        ("pull-evaluation-tests.yaml", "evaluation", "kyma-companion"),
        ("pull-api-tests.yaml", "api-tests", "kyma-companion"),
        ("pull-e2e-tests-doc-indexer.yaml", "e2e-tests", "kyma-companion-indexer"),
    ],
)
def test_pr_test_inputs_use_the_reviewed_commit_and_image_digest(caller, job, image):
    jobs = workflow(caller)["jobs"]
    wait = jobs["wait-for-build"]
    assert wait["environment"] == "e2e"
    build_wait = next(step for step in wait["steps"] if step.get("env", {}).get("GIT_REF"))
    assert build_wait["env"]["GIT_REF"] == "${{ github.event.pull_request.head.sha }}"
    resolve = next(step for step in wait["steps"] if step.get("id") == "image")
    assert resolve["env"]["IMAGE_TAG"] == (
        "europe-docker.pkg.dev/kyma-project/dev/" + image + ":${{ github.event.pull_request.head.sha }}"
    )
    assert jobs[job]["with"]["IMAGE_NAME"] == "${{ needs.wait-for-build.outputs.image }}"
    if caller != "pull-e2e-tests-doc-indexer.yaml":
        assert jobs[job]["with"]["TEST_REF"] == "${{ github.event.pull_request.head.sha }}"
    else:
        assert jobs[job]["with"]["CHECKOUT_REF"] == "${{ github.event.pull_request.base.sha }}"


@pytest.mark.parametrize("name", ["pull-build-image.yaml", "pull-build-image-indexer.yaml"])
def test_build_publishes_an_explicit_head_commit_tag(name):
    jobs = workflow(name)["jobs"]
    build = jobs.get("build", jobs.get("build-indexer"))
    assert jobs["gate"]["environment"] == "e2e"
    assert build["needs"] == "gate"
    assert build["with"]["tags"] == "${{ github.event.pull_request.head.sha }}"


def test_report_job_consumes_only_data_and_uses_trusted_code():
    jobs = workflow("evaluation-test-reusable.yaml")["jobs"]
    tests = jobs["evaluation-tests"]
    assert tests["environment"] == "e2e"
    assert all("render_metrics.py" not in step.get("run", "") for step in tests["steps"])
    exports = [step for step in tests["steps"] if step.get("with", {}).get("name") == "evaluation-report-data"]
    assert len(exports) == 1
    assert exports[0]["with"]["path"].splitlines() == [
        "tests/blackbox/metrics.json",
        "tests/blackbox/baseline_metrics.json",
    ]
    report = jobs["render-report"]
    assert report["permissions"] == {"contents": "read", "actions": "read"}
    checkout = next(step for step in report["steps"] if step.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["ref"] == "${{ github.workflow_sha }}"
    assert checkout["with"]["path"] == "trusted-source"
    assert checkout["with"]["persist-credentials"] is False
    download = next(step for step in report["steps"] if step.get("id") == "download")
    assert download["with"]["path"] == "report-input"
    render = next(step for step in report["steps"] if step.get("id") == "render")
    assert render["run"].strip() == (
        "python3 trusted-source/scripts/python/render-evaluation-report.py --input-dir report-input --output-dir report"
    )
    export = report["steps"][-1]
    assert export["with"]["path"] == "report/index.html"
    assert export["if"] == "steps.render.outcome == 'success'"
    assert export["with"]["overwrite"] is True


def test_publication_binds_to_the_trusted_job_artifact_id_not_an_attacker_chosen_name():
    reusable = workflow("evaluation-test-reusable.yaml")
    # PyYAML 1.1 interprets the GitHub Actions 'on' key as True.
    trigger = reusable.get("on", reusable.get(True))
    assert trigger["workflow_call"]["outputs"]["report_artifact_id"]["value"] == (
        "${{ jobs.render-report.outputs.artifact_id }}"
    )
    assert reusable["jobs"]["render-report"]["outputs"]["artifact_id"] == "${{ steps.report.outputs.artifact-id }}"
    deploy = workflow("pull-evaluation-tests.yaml")["jobs"]["deploy-report"]
    assert "needs.evaluation.outputs.report_artifact_id != ''" in deploy["if"]
    download = next(step for step in deploy["steps"] if step.get("id") == "download")
    assert download["with"]["artifact-ids"] == "${{ needs.evaluation.outputs.report_artifact_id }}"
    assert "name" not in download["with"]
    assert download["with"]["merge-multiple"] is True


def test_untrusted_artifact_code_and_html_are_never_used(tmp_path):
    inputs = tmp_path / "input"
    inputs.mkdir()
    attack = "<!--<script></script><SCRIPT>window.STOLEN='synthetic-secret'</SCRIPT>"
    (inputs / "metrics.json").write_text(json.dumps({"scenarios": [{"description": attack}]}))
    (inputs / "baseline_metrics.json").write_text(json.dumps({"run": {"model_name": attack}}))
    (inputs / "render_metrics.py").write_text("raise RuntimeError('untrusted renderer executed')")
    (inputs / "index.html").write_text(attack)
    output = tmp_path / "report"
    completed = subprocess.run(
        [sys.executable, str(HELPER), "--input-dir", str(inputs), "--output-dir", str(output)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert sorted(path.name for path in output.iterdir()) == ["index.html"]
    html = (output / "index.html").read_text()
    assert attack not in html
    assert r"\u003c/script\u003e" in html
    embedded = html.split("window.__METRICS__ = ", 1)[1].split(";</script>", 1)[0]
    assert json.loads(embedded)["scenarios"][0]["description"] == attack
    assert "untrusted renderer executed" not in html
    assert "DOMPurify" not in html
    assert "marked.parse" not in html
    assert "return esc(text);" in html
    assert 'class="resp">${renderResponseText(q.actual_response)}' in html


@pytest.mark.parametrize("data", [[], {"summary": []}, {"run": []}, {"scenarios": {}}, {"scenarios": ["invalid"]}])
def test_invalid_metrics_shape_is_rejected(report_helper, tmp_path, data):
    path = tmp_path / "metrics.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        report_helper.read_metrics(path)


def test_oversized_metrics_are_rejected_without_unbounded_read(report_helper, monkeypatch, tmp_path):
    monkeypatch.setattr(report_helper, "MAX_REPORT_BYTES", 16)
    path = tmp_path / "metrics.json"
    path.write_text(json.dumps({"description": "synthetic" * 10}))
    with pytest.raises(ValueError, match="size limit"):
        report_helper.read_metrics(path)


def test_symlink_inputs_and_prepopulated_output_are_rejected(report_helper, tmp_path):
    path = tmp_path / "metrics.json"
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    path.symlink_to(outside)
    with pytest.raises(ValueError, match="regular file"):
        report_helper.read_metrics(path)
    path.unlink()
    path.write_text("{}")
    output = tmp_path / "output"
    output.mkdir()
    (output / "untrusted.html").write_text("synthetic")
    with pytest.raises(ValueError, match="empty"):
        report_helper.render_report(tmp_path, output)


@pytest.mark.parametrize("valid", [True, False])
def test_digest_resolution_validates_the_registry_result(tmp_path, valid):
    steps = workflow("pull-evaluation-tests.yaml")["jobs"]["wait-for-build"]["steps"]
    resolve = next(step for step in steps if step.get("id") == "image")
    binary = tmp_path / "docker"
    digest = "sha256:" + "a" * 64 if valid else "invalid-digest"
    binary.write_text("#!/bin/sh\nprintf '%s\n' '" + digest + "'\n")
    binary.chmod(0o700)
    output = tmp_path / "outputs"
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"], "GITHUB_OUTPUT": str(output)}
    env["IMAGE_TAG"] = "registry.example.com/companion:" + "b" * 40
    completed = subprocess.run(["bash", "-c", resolve["run"]], env=env, capture_output=True, check=False)
    assert (completed.returncode == 0) is valid
    if valid:
        assert output.read_text().strip() == "image=registry.example.com/companion@" + digest
    else:
        assert not output.exists()
