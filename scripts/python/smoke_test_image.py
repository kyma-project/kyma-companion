"""Start the built image and verify its probes without enterprise dependencies."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from uuid import uuid4

EXPECTED_STATUS = 503
STARTUP_TIMEOUT_SECONDS = 120
EXPECTED_PROBES = {
    "readyz": {
        "is_hana_initialized": False,
        "is_redis_initialized": True,
        "are_models_initialized": False,
        "is_key_store_initialized": True,
    },
    "healthz": {
        "is_hana_healthy": False,
        "is_redis_healthy": False,
        "is_usage_tracker_healthy": True,
        "is_key_store_healthy": True,
        "llms": {},
    },
}


def check_probe(url: str, expected: dict[str, bool | dict], container: str) -> None:
    """Wait for HTTP startup, then require the expected degraded probe response."""
    deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        try:
            try:
                with urlopen(url, timeout=5) as response:
                    status, body = response.status, response.read()
            except HTTPError as error:
                with error:
                    status, body = error.code, error.read()
        except (URLError, TimeoutError):
            running = subprocess.check_output(
                ["docker", "inspect", "--format={{.State.Running}}", container], text=True
            ).strip()
            if running != "true":
                raise RuntimeError("Container exited before its probes became available") from None
            time.sleep(1)
            continue
        actual = json.loads(body)
        print(f"{url}: HTTP {status}, {json.dumps(actual)}", flush=True)
        if status != EXPECTED_STATUS or actual != expected:
            raise RuntimeError(f"Unexpected probe response; expected HTTP {EXPECTED_STATUS} and {expected}")
        return
    raise TimeoutError(f"Probe did not respond within {STARTUP_TIMEOUT_SECONDS}s: {url}")


def smoke_test(image: str) -> None:
    """Mount synthetic config and a disposable EC key, then check the real app."""
    container = f"companion-smoke-{uuid4().hex}"
    config_source = Path(__file__).resolve().parents[2] / "tests/image/config.json"
    with TemporaryDirectory(prefix="companion-smoke-") as temporary_directory:
        config_dir = Path(temporary_directory)
        # The image runs as uid 5678 and needs read access to these disposable files.
        config_dir.chmod(0o755)
        shutil.copyfile(config_source, config_dir / "config.json")
        subprocess.run(
            [
                "openssl",
                "ecparam",
                "-name",
                "prime256v1",
                "-genkey",
                "-noout",
                "-out",
                str(config_dir / "encryption_key.pem"),
            ],
            check=True,
        )
        for path in config_dir.iterdir():
            path.chmod(0o644)
        try:
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--detach",
                    "--name",
                    container,
                    "--publish",
                    "127.0.0.1::8000",
                    "--mount",
                    f"type=bind,src={config_dir},dst=/etc/companion-smoke,readonly",
                    "--env",
                    "CONFIG_PATH=/etc/companion-smoke/config.json",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges",
                    image,
                ],
                check=True,
            )
            address = subprocess.check_output(["docker", "port", container, "8000/tcp"], text=True).strip()
            for endpoint, expected in EXPECTED_PROBES.items():
                check_probe(f"http://{address}/{endpoint}", expected, container)
        finally:
            subprocess.run(["docker", "logs", "--tail", "100", container], check=False)
            subprocess.run(["docker", "rm", "--force", container], check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="Locally built Companion image")
    smoke_test(parser.parse_args().image)
