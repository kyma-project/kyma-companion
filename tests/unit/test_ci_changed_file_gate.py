"""Contract checks for the filename-independent unit-test gate."""

from pathlib import Path

import yaml


def test_changed_filenames_never_enter_detection_shell_scripts():
    """Filenames containing shell syntax cannot be substituted into executable scripts."""
    workflow = yaml.safe_load((Path(__file__).parents[2] / ".github/workflows/unit-test.yaml").read_text())
    detection = workflow["jobs"]["check-if-test-is-needed"]
    scripts = "\n".join(step.get("run", "") for step in detection["steps"])
    assert "changed-files.outputs" not in scripts
