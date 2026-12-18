# Tic Talk — AI English Speaking Tutor

**[Live demo → tictalk-web.onrender.com](https://tictalk-web.onrender.com)**  ·  Built by [Mohamed Jasam Abdul Salam](https://jasam-portfolio.vercel.app)

> **This is a showcase repository.** It holds the architecture, design decisions, screenshots and a few
> selected source files. The full source code is private. **Full source is available on request for
> interviews and code reviews.** See [About this repository](#about-this-repository).

Practise spoken English with **Arya**, an AI tutor. Talk by voice or text and see corrections as you go.

- **Topic conversations.** The reply streams in as it's written, a natural voice reads it aloud, and each of your
  sentences gets a word-by-word grammar correction.
- **Interview practice.** Self-introduction, behavioral (STAR) and strengths/weaknesses questions.
- **Speaking practice.** Answer a prompt out loud for 30–90 seconds. You get scores for grammar, vocabulary and
  fluency, your pace, a count of filler words and a model answer.
- **Idioms & phrases.** Turn a plain sentence into three natural idiomatic versions.
- **Profile & progress.** Your English level shapes every AI prompt. You also get an avatar, stats, your past
  conversations and your score trend.

<p align="center">
  <img src="docs/screenshots/chat.png" width="72%" alt="Chat with streaming replies and inline grammar corrections" />
  <img src="docs/screenshots/chat-mobile.png" width="24%" alt="Mobile chat" />
</p>

| Home (3D scene) | Topics | Speaking practice (mobile) |
| --- | --- | --- |
| ![Home](docs/screenshots/home.png) | ![Topics](docs/screenshots/topics.png) | ![Speaking](docs/screenshots/speaking-mobile.png) |

---

## Tech stack

- **Frontend:** Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS v4, Spline 3D scenes, Playwright.
- **Backend:** Python 3.12, Django 5.2, Django REST Framework, Pydantic, uv, pytest, ruff.
- **AI:** Groq (gpt-oss-120b for chat, Whisper for speech-to-text, Orpheus for text-to-speech).
- **Infra:** Docker (multi-stage, non-root), docker-compose, PostgreSQL 17, GitHub Actions CI, Render.

## Architecture

```mermaid
flowchart LR
  B[Browser / phone] -->|HTTPS| N[Next.js 16<br/>App Router + Tailwind]
  N -->|/api/* proxy<br/>same-origin cookies + CSRF| D[Django 5 + DRF<br/>ASGI / uvicorn]
  D --> P[(PostgreSQL)]
  D -->|chat · JSON mode| G1[Groq gpt-oss-120b]
  D -->|speech-to-text| G2[Groq Whisper v3 turbo]
  D -->|text-to-speech| G3[Groq Orpheus TTS]
  D -.->|avatars| S[(S3 / Cloudflare R2)]
```

### How one chat turn works

1. The browser records audio with `MediaRecorder`. Web Audio silence detection ends the turn when you stop talking.
2. `POST /api/transcribe/` sends the audio to Whisper and returns the text.
3. `POST /api/conversations/{id}/messages/` returns a **Server-Sent Events** stream. Two calls run in parallel:
   - the tutor's reply, using the topic persona, your level and the last 12 messages, streamed token by token as
     `delta` events;
   - a structured grammar check (JSON validated with Pydantic), sent as a `correction` event and shown as a diff
     under your message.
4. The reply is split into sentences. Each one goes through `/api/speak/` (TTS), and the next sentence is fetched
   while the current one plays.

See it in code: [`tutor/views.py`](code-samples/backend/tutor/views.py) (server side) and
[`lib/api.ts`](code-samples/frontend/lib/api.ts) → `streamMessage()` (client side).

### Design decisions

| Decision | Why |
| --- | --- |
| Next.js proxies `/api` to Django (rewrites) | One origin: session cookies and CSRF work without CORS or tokens in localStorage. |
| Django session auth, Argon2 hashing | Built-in, well-tested security. No hand-rolled JWT handling. |
| All AI calls go through one module ([`core/llm.py`](code-samples/backend/core/llm.py)) | One place for timeouts, retries, schema validation and test mocks. |
| Hosted models instead of local ones | The college version loaded 2.4 GB of local models at import. Now the API container is small and starts in seconds. |
| SSE over plain HTTP, not WebSockets | One-way token streaming needs nothing more, and it works through standard proxies. |
| Conversations are created on the first message | Opening a topic and leaving doesn't fill your history with empty chats. |

## Security

- Passwords are hashed with Argon2 and checked by Django's validators. Logins are rate limited, and a failed login
  gives the same error whether or not the email exists.
- CSRF is enforced on every write, including login and register. Cookies are `HttpOnly`, `Secure` and
  `SameSite=Lax`, and HSTS is on in production.
- Every query is scoped to the logged-in user. Requests for another user's data return 404.
- Per-user rate limits on AI endpoints (burst and daily) cap API cost
  ([`core/throttles.py`](code-samples/backend/core/throttles.py)).
- Input is length-limited. Avatars are checked for type and size, then re-encoded and stripped of metadata.
  Prompts guard against prompt injection.
- Errors shown to users are generic; details go only to server logs.

## Testing & CI

- **40 backend tests** (pytest) with every AI call mocked. Example:
  [`tests/test_tutor.py`](code-samples/backend/tests/test_tutor.py) checks the SSE event stream end to end.
- **Playwright end-to-end tests** on Chromium and WebKit, with the API mocked.
- **GitHub Actions CI** ([`ci.yml`](code-samples/ci/ci.yml)) on every push and pull request:
  - backend: ruff lint and format check, migrations up to date, pytest against a real PostgreSQL service,
    `manage.py check --deploy`;
  - frontend: ESLint, TypeScript type check, production build, Playwright E2E tests;
  - Docker: builds both images once the other jobs pass.

## Deployment

- Both services ship as **multi-stage, non-root Docker images** with health checks
  ([backend](code-samples/infra/backend.Dockerfile), [frontend](code-samples/infra/frontend.Dockerfile)).
- [`docker-compose.yml`](code-samples/infra/docker-compose.yml) runs PostgreSQL, the Django API and the Next.js app
  together as a production-like local stack.
- Production runs on **Render** (API, web app and managed PostgreSQL). Avatar uploads support S3-compatible object
  storage (for example Cloudflare R2), because the hosting disk is wiped on every deploy.

## Background

This started as a college project and was rebuilt from scratch. The original stored passwords in plaintext, used a
hardcoded `admin/admin` login, had no conversation memory, and loaded local models at import. The 3D Spline scenes
and the screen flow from the original were kept.

## About this repository

This repository is a **showcase**, not the full project. [`code-samples/`](code-samples/) holds a few selected
files, copied unchanged from the private source, to show how the key parts are built. On their own they don't make
a runnable app.

**Full source is available on request** for interviews and code reviews:
[LinkedIn](https://linkedin.com/in/jasam-abdulsalam-522676263) · [Portfolio](https://jasam-portfolio.vercel.app).

## License

Copyright © 2026 Mohamed Jasam Abdul Salam. **All rights reserved.** You may view this repository on GitHub.
You may not copy, modify, distribute or use any part of it without written permission. See [LICENSE](LICENSE).
