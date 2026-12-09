# Image smoke test

The PR image job builds the Companion Dockerfile, starts its default command, and
requests `/readyz` and `/healthz` through the published HTTP port. It uses this
directory's synthetic config and generates a disposable EC private key for the
container's key store. No enterprise credentials are needed.

Both endpoints must return HTTP 503 with the expected JSON state: HANA, Redis
health, and LLMs are unavailable; the key store and usage tracker are healthy.
Redis readiness is true because it checks client initialization rather than a
successful connection. An unexpected status, response body, startup timeout, or
container exit fails the job. This verifies startup and degraded probe behavior;
it does not establish readiness for real chat traffic.

Run locally with Docker, Python 3, and OpenSSL installed:

```sh
docker build --tag kyma-companion:smoke-test .
python3 scripts/python/smoke_test_image.py kyma-companion:smoke-test
```

The checker prints probe responses and container logs, then removes the container
and temporary configuration/key files on success or failure.
