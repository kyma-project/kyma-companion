import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from email.message import Message
from typing import IO

##############################################################################
# NOTE: This script is used in the GitHub Actions workflow.
# Make sure any changes are compatible with the existing workflows.
#
# It uses the Python standard library only, on purpose: the jobs that run it hold GITHUB_TOKEN and
# other secrets, so no third-party package (and no requirements file to pin and hash) may be
# installed for it. Keep it that way.
##############################################################################

# This script waits for git check to be completed.
# There are two types of git statuses i.e. check runs and statuses.
# For more information, see
# noqa: E501
# https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/collaborating-on-repositories-with-code-quality-features/about-status-checks#types-of-status-checks-on-github

# Required env variables:
# - GITHUB_TOKEN          - GitHub token for authentication.
# - REPOSITORY_FULL_NAME  - Repository name including owner name e.g. kyma-project/kyma-companion.
# - GIT_REF               - Git reference to check for the
#                           check run (i.e. sha, branch name or tag name).
# - GIT_CHECK_RUN_NAME    - Name of the git check to wait for.
# - INTERVAL              - Interval in seconds to wait before check the status again.
# - TIMEOUT               - Timeout in seconds to wait for the check run to complete before failing.

HTTP_OK = 200
GITHUB_API = "https://api.github.com"
REQUEST_TIMEOUT = 30  # seconds per API call, so a stalled connection cannot hang the job until its own timeout


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuses redirects (they surface as HTTPError): urllib would re-send the Authorization header."""

    def redirect_request(
        self, req: urllib.request.Request, fp: IO[bytes], code: int, msg: str, headers: Message, newurl: str
    ) -> None:
        """Never build a follow-up request."""
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _next_link(link_header: str | None) -> str | None:
    """Returns the URL of the rel="next" entry of a Link header, or None."""
    # e.g. <https://api.github.com/...&page=2>; rel="next", <https://api.github.com/...&page=5>; rel="last"
    for url, params in re.findall(r"<([^>]*)>([^<]*)", link_header or ""):
        if re.search(r'rel\s*=\s*"?next"?(?![\w-])', params):
            return url
    return None


def read_inputs() -> dict:
    """Returns the dict with configs read from the environment variables."""
    github_token = os.environ.get("GITHUB_TOKEN")
    if github_token is None or github_token == "":
        sys.exit("ERROR: Env GITHUB_TOKEN is missing")

    repository_full_name = os.environ.get("REPOSITORY_FULL_NAME")
    if repository_full_name is None or repository_full_name == "":
        sys.exit("ERROR: Env REPOSITORY_FULL_NAME is missing")

    git_ref = os.environ.get("GIT_REF")
    if git_ref is None or git_ref == "":
        sys.exit("ERROR: Env GIT_REF is missing")

    git_check_run_name = os.environ.get("GIT_CHECK_RUN_NAME")
    if git_check_run_name is None or git_check_run_name == "":
        sys.exit("ERROR: Env GIT_CHECK_RUN_NAME is missing")

    # read and convert to integer.
    timeout_str = os.environ.get("TIMEOUT")  # seconds
    try:
        if timeout_str is not None:
            timeout = int(timeout_str)
        else:
            sys.exit("ERROR: Env TIMEOUT is missing")
    except ValueError:
        sys.exit("ERROR: Env TIMEOUT is not an integer")

    # read and convert to integer.
    interval_str = os.environ.get("INTERVAL")  # seconds
    try:
        if interval_str is not None:
            interval = int(interval_str)
        else:
            sys.exit("ERROR: Env INTERVAL is missing")
    except ValueError:
        sys.exit("ERROR: Env INTERVAL is missing or not an integer")

    return {
        "token": github_token,
        "repository_full_name": repository_full_name,
        "git_ref": git_ref,
        "git_check_run_name": git_check_run_name,
        "timeout": timeout,
        "interval": interval,
    }


def print_inputs(inputs: dict) -> None:
    """Prints the configurations."""
    print("**** Using the following configurations: ****", flush=True)
    print("Repository Full Name: {}".format(inputs["repository_full_name"]), flush=True)
    print("Git REF : {}".format(inputs["git_ref"]), flush=True)
    print("Git Check Run Name : {}".format(inputs["git_check_run_name"]), flush=True)
    print("Timeout : {}".format(inputs["timeout"]), flush=True)
    print("Interval : {}".format(inputs["interval"]), flush=True)


def fetch_check_runs(repo: str, git_ref: str, token: str, api_base: str = GITHUB_API) -> dict:
    """Fetches the check runs from GitHub (all pages)."""
    # https://docs.github.com/en/rest/checks/runs?apiVersion=2022-11-28#list-check-runs-for-a-git-reference
    # GitHub's default page size is 30; repos with many parallel jobs can exceed that,
    # causing the target check run to be silently missed. Fetch 100 per page (API max)
    # and follow Link headers until all pages are consumed.
    url = f"{api_base}/repos/{repo}/commits/{git_ref}/check-runs?per_page=100"
    req_headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Authorization": f"Bearer {token}",
        "User-Agent": "wait-for-commit-check",
    }

    print(f"Fetching check runs from {url}", flush=True)
    all_check_runs = []
    next_url: str | None = url
    while next_url:
        # The token is sent with every request, so only ever talk to the API itself.
        if not next_url.startswith(f"{api_base}/"):
            raise Exception(f"Refusing to follow a link outside of {api_base}: {next_url}")
        request = urllib.request.Request(next_url, headers=req_headers)
        try:
            with _opener.open(request, timeout=REQUEST_TIMEOUT) as response:
                status = response.status
                body = response.read()
                link_header = response.headers.get("Link")
        except urllib.error.HTTPError as error:
            raise Exception(
                f"API call failed. Status code: {error.code}, {error.read().decode(errors='replace')}"
            ) from error
        if status != HTTP_OK:
            raise Exception(f"API call failed. Status code: {status}, {body.decode(errors='replace')}")
        all_check_runs.extend(json.loads(body).get("check_runs", []))
        next_url = _next_link(link_header)

    return {"check_runs": all_check_runs}


def get_latest_check_run(check_run_name: str, check_runs: dict) -> dict | None:
    """Returns the latest check run by name."""
    result = None
    latest_start_time = None
    for run in check_runs:
        if run["name"] == check_run_name:
            start_time = run["started_at"]  # e.g. "2024-07-23T14:04:47Z"
            parsed_dt = datetime.datetime.strptime(start_time, "%Y-%m-%dT%H:%M:%SZ")
            if latest_start_time is None or parsed_dt > latest_start_time:
                latest_start_time = parsed_dt
                result = run
    return result


def main() -> None:
    """Main"""
    inputs = read_inputs()
    print_inputs(inputs)

    start_time = time.time()  # seconds
    while True:
        print(
            "****************************************************************************************",
            flush=True,
        )
        # Sleep for `interval`.
        # sleeping before first check, so that any pending workflow on Git ref is triggered/updated.
        time.sleep(inputs["interval"])

        # check if timeout has reached.
        elapsed_time = time.time() - start_time
        print(
            "Elapsed time: {} secs (timeout: {} secs)".format(elapsed_time, inputs["timeout"]),
            flush=True,
        )
        if elapsed_time > inputs["timeout"]:
            print("Error: Timed out!", flush=True)
            sys.exit(1)

        # fetch check runs from GitHub.
        check_runs = fetch_check_runs(inputs["repository_full_name"], inputs["git_ref"], inputs["token"])

        # extract the latest check run (because there may be multiple runs by same name).
        latest_check_run = get_latest_check_run(inputs["git_check_run_name"], check_runs["check_runs"])
        if latest_check_run is None:
            print("Check run not found. Waiting...", flush=True)
            continue

        # print details of the latest check run.
        print(
            "Found Check run: {} ({})".format(latest_check_run["name"], latest_check_run["html_url"]),
            flush=True,
        )
        print("Check run Head-SHA: {}".format(latest_check_run["head_sha"]), flush=True)
        print("Check run start-at: {}".format(latest_check_run["started_at"]), flush=True)
        print("Check run status: {}".format(latest_check_run["status"]), flush=True)
        print(
            "Check run conclusion: {}".format(latest_check_run["conclusion"]),
            flush=True,
        )

        if latest_check_run["status"] != "completed":
            print("Check run not completed. Waiting...", flush=True)
            continue

        if latest_check_run["conclusion"] == "success":
            print("Check run completed with success.", flush=True)
            sys.exit(0)

        # https://docs.github.com/en/rest/checks/runs?apiVersion=2022-11-28#list-check-runs-for-a-git-reference
        if latest_check_run["conclusion"] in [
            "failure",
            "neutral",
            "cancelled",
            "skipped",
            "timed_out",
        ]:
            print("Check run completed with failure.", flush=True)
            sys.exit(1)


if __name__ == "__main__":
    main()
