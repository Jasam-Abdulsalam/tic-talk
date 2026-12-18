# Code samples

Selected files from the private Tic Talk source, copied unchanged. They show how the key parts are built.
On their own they don't make a runnable app: models, settings, prompts, the rest of the UI and the other
services are not included.

| File | What it shows |
| --- | --- |
| [`backend/tutor/views.py`](backend/tutor/views.py) | Native async Django view that streams the tutor's reply as Server-Sent Events while a grammar check runs in parallel; per-user data scoping; rate limiting; cleanup when the client disconnects. |
| [`backend/core/llm.py`](backend/core/llm.py) | The single entry point for every LLM call: token streaming, Pydantic-validated JSON output with one retry, timeouts, and a prompt-injection guardrail. |
| [`backend/core/throttles.py`](backend/core/throttles.py) | Per-user burst, daily and text-to-speech rate limits that cap AI cost. |
| [`backend/tests/test_tutor.py`](backend/tests/test_tutor.py) | pytest tests with the AI mocked, including an end-to-end check of the SSE event stream. |
| [`frontend/lib/api.ts`](frontend/lib/api.ts) | Typed TypeScript API client: CSRF handling, consistent error mapping, and an SSE reader built on `fetch` + `ReadableStream` (because `EventSource` can't POST). |
| [`infra/backend.Dockerfile`](infra/backend.Dockerfile) | Multi-stage Python image with cached `uv` dependency layer, non-root user and a health check. |
| [`infra/frontend.Dockerfile`](infra/frontend.Dockerfile) | Multi-stage Next.js standalone image running as a non-root user. |
| [`infra/docker-compose.yml`](infra/docker-compose.yml) | Production-like local stack: PostgreSQL + Django API + Next.js, started in health-check order. |
| [`ci/ci.yml`](ci/ci.yml) | The GitHub Actions pipeline: lint, migrations check, tests against PostgreSQL, deploy checks, type check, build, Playwright E2E, Docker builds. Stored here as a sample, so it does not run in this repository. |

Copyright © 2026 Mohamed Jasam Abdul Salam. All rights reserved. See [LICENSE](../LICENSE).
