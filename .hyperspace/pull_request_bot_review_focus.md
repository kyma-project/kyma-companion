# Custom Review Focus

## Security Gate for `pull_request_target` Workflows

Any GitHub Actions workflow triggered by `pull_request_target` that runs PR-influenced code or uses secrets **must** be gated by the `e2e` GitHub environment, which requires codeowner approval before the job runs. The former `check-codeowner-auth` action and `authorize` job were removed because they depended on `GIT_BOT_TOKEN`, which is no longer available; do **not** ask for them to be added back. Flag a violation if any of the following are true:

1. **Missing environment gate** — The workflow has no job that sets `environment: e2e`.
2. **Broken `needs` chain** — Any other job in the workflow does not set `environment: e2e` itself and is not protected by a direct or transitive dependency on the gated job. The dependency chain must prevent execution unless the environment gate has passed; flag job-level conditions such as `if: always()` that allow execution when the gated job was skipped or rejected, even if `needs` is present.
3. **Gate removed or weakened** — A PR modifies an existing `pull_request_target` workflow and removes or bypasses the `environment: e2e` setting or the `needs` dependency on the gated job.

### Expected Pattern

```yaml
jobs:
  gate:
    runs-on: ubuntu-latest
    environment: e2e # requires codeowner approval
    steps:
      - run: echo "environment gate passed"

  # Every subsequent job must include `needs: gate`
  # (directly, or transitively via another job that needs gate)
  build:
    needs: gate
    ...
```

A single job may also set `environment: e2e` directly instead of using a separate `gate` job, as long as every other job in the workflow depends on it.

### Exempt Workflows

Workflows triggered only on `pull_request_target` type `closed` that never check out or execute PR code and never expose secrets to PR-controlled input may omit the gate. Today these are `cleanup-eval-baseline-artifacts.yaml` and `update-eval-baseline.yaml`; each documents the reason in a comment at the top of the file. Flag any change that makes such a workflow check out the PR head or run PR-controlled code without the gate.

### Scope

- Applies to **new, modified, and existing** workflow files under `.github/workflows/`.
- Only workflows with `pull_request_target` in their `on:` trigger are in scope.
- Workflows using only `pull_request`, `push`, `schedule`, or `workflow_dispatch` are **not** in scope.

---

## Exception Leakage in Logging and HTTP Responses

Flag any code that embeds exception objects in log messages or returns exception details in HTTP responses.

### Rule 1 — No explicit exception interpolation in log calls

`logger.exception(...)` already captures and appends the full traceback automatically. `logger.error(...)` should only be used for simple messages without exception context; if exception context is needed, use `logger.exception(...)` instead. Embedding the exception in the message string is redundant and produces duplicate or incomplete error output.

**Flag any of the following patterns:**

```python
# BAD — redundant interpolation in logger.exception
logger.exception(f"Something failed: {e}")
logger.exception(f"Something failed: {str(e)}")
logger.exception("Something failed: %s", e)

# BAD — embedding exception in logger.error when logger.exception should be used
logger.error(f"Something failed: {e}")
logger.error(f"Something failed: {str(e)}")
logger.error("Something failed: %s", e)
```

**Expected pattern:**

```python
# GOOD — clean message, traceback appended automatically
logger.exception("Something failed")

# GOOD — logger.error with a plain message (no exception context needed)
logger.error("Validation failed for field X")
```

### Rule 2 — No exception details in HTTP response bodies

Exception messages must not be forwarded to HTTP clients. Leaking internal error details (stack traces, exception strings, library internals) can expose sensitive implementation information.

**Flag any of the following patterns:**

```python
# BAD — exception forwarded to client
raise HTTPException(status_code=500, detail=str(e))
raise HTTPException(status_code=500, detail=f"Error: {e}")
return JSONResponse(status_code=500, content={"error": str(e)})
```

**Expected pattern:**

```python
# GOOD — generic message to client, full detail captured in logs
logger.exception("Unexpected error processing request")
raise HTTPException(status_code=500, detail="Internal server error")
```

### Scope

- Applies to all Python source files (`.py`) in the PR diff.
- Both new code and modifications to existing code are in scope.
- Test files are **not** in scope.
