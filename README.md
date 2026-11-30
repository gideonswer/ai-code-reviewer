# Margin

Margin is a GitHub App that reviews pull requests. When a pull request is opened or updated, it reads the diff, runs a set of security and correctness rules, asks a language model to look for logic problems, and posts the result as a single review with comments on the exact lines involved.

It runs entirely on free tiers: a GitHub App, a free Render web service, and a free Gemini or Groq API key.

| | |
|---|---|
| **Live dashboard and playground** | [margin-code-reviewer.onrender.com](https://margin-code-reviewer.onrender.com) |
| **A real review on a pull request** | [gideonswer/margin-test#1](https://github.com/gideonswer/margin-test/pull/1) |
| **Install it on your own repository** | [github.com/apps/margin-review-gideon](https://github.com/apps/margin-review-gideon) |

The live service runs on Render's free tier and sleeps when idle, so the first request can take up to a minute.

### A review on GitHub

Margin posts one review per pull request: a summary with a count of findings by severity, then a comment on each line that needs attention.

![Margin's review summary on a pull request](docs/pr-summary.png)

Where a fix fits on the line, the comment includes a suggestion that can be applied with one click.

![An inline comment with a suggested fix](docs/pr-suggestion.png)

Critical findings fail the "Margin review" check, so branch protection can block the merge.

![The Margin review check in the Checks tab](docs/pr-check.png)

### The dashboard

![Margin dashboard showing a review of a refund handler](docs/dashboard.png)

## What it does

- **Inline review comments.** Findings are attached to the changed line, with a severity (critical, warning or note), a category and a fix. Where the model proposes a one-line fix, it is posted as a GitHub suggestion that can be applied with one click.
- **Rules before the model.** Twenty-four pattern rules catch committed secrets (AWS, GitHub, Stripe, Slack, Google and private keys), SQL built from strings, `eval`, `shell=True`, unsafe YAML and pickle, disabled TLS checks, XSS sinks and common Python and JavaScript bugs. Rules are deterministic, cost nothing and keep working when no model is available.
- **Two free model providers with fallback.** Gemini is tried first and Groq second (configurable). If one is rate limited, the other takes the request. If both fail, the review still posts with rule findings only.
- **Check runs.** Each review creates a "Margin review" check that fails when critical issues are found, so branch protection can block the merge.
- **Re-run on demand, without repeating itself.** Comment `/margin review` on any pull request, or push new commits. Margin reads the comments it already left and only posts findings that are new.
- **Per-repository settings** in a `.margin.yml` file.
- **Dashboard and playground.** A web page lists recent reviews and lets anyone paste a diff and see a review without installing anything.
- **Careful with private code.** Secrets are masked before code is sent to a model. Reviews of private repositories never appear on the public dashboard.

## How it works

```mermaid
sequenceDiagram
    participant GH as GitHub
    participant M as Margin (FastAPI)
    participant R as Rules
    participant L as Gemini / Groq
    GH->>M: pull_request webhook (HMAC signed)
    M-->>GH: 202 Accepted
    M->>GH: installation token, PR, changed files, .margin.yml
    M->>R: added lines
    M->>L: numbered diff, secrets masked
    L-->>M: JSON comments
    M->>M: validate lines, dedupe, rank, cap
    M->>GH: one review with inline comments + check run
```

The model sees each file as a diff with new-file line numbers, so it can point at exact lines. Every comment it returns is checked: the file must be in the diff, and the line must be an added line (or within three lines of one, in which case it snaps to the nearest). Anything else is dropped. If GitHub still rejects an inline comment, for example because someone force-pushed during the review, Margin falls back to listing the findings in the review body.

## Project layout

```
app/
  main.py        FastAPI app: webhook, dashboard, playground API
  github.py      GitHub App auth (JWT -> installation token) and REST calls
  diff.py        Unified diff parser with line-number mapping
  rules.py       Pattern rules for secrets, injection and common bugs
  llm.py         Gemini and Groq clients with provider fallback
  reviewer.py    Batching, prompt, validation, dedupe, .margin.yml
  store.py       SQLite history for the dashboard
  templates/     Jinja templates
  static/        CSS and the diff renderer
tests/           60 tests, including an end-to-end webhook run against a mocked GitHub API
examples/        A deliberately flawed diff used by the playground
```

## Setup

### 1. Get a free model key

Set at least one. Neither needs a card.

- **Gemini:** create a key at [Google AI Studio](https://aistudio.google.com/apikey). The default model is `gemini-flash-latest`, Google's alias for the current Flash model. To pin a version, copy an exact model ID from AI Studio into `GEMINI_MODEL`.
- **Groq:** create a key at [console.groq.com/keys](https://console.groq.com/keys). The default model is `openai/gpt-oss-120b`.

### 2. Run it locally

```bash
git clone https://github.com/gideonswer/ai-code-reviewer.git
cd ai-code-reviewer
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env      # then fill in GEMINI_API_KEY and/or GROQ_API_KEY
uvicorn app.main:app --reload
```

Open http://localhost:8000, click **Load the refund example**, then **Review changes**. The playground works without any GitHub setup.

Run the tests with `pytest`.

### 3. Deploy to Render (free)

1. Push this repository to GitHub.
2. In Render, choose **New > Blueprint** and select the repository. `render.yaml` creates a free web service.
3. Fill in `GEMINI_API_KEY` and/or `GROQ_API_KEY`. Leave the GitHub values for now.
4. After the first deploy, copy the service URL (for example `https://margin-code-reviewer.onrender.com`) into `PUBLIC_BASE_URL`.
5. Copy the generated `GITHUB_WEBHOOK_SECRET` value; you need it in the next step.

Render's free tier sleeps after 15 minutes without traffic. GitHub waits 10 seconds for a webhook reply, so the first event after a quiet period can time out while the service wakes. Re-run it from the app's **Advanced > Recent deliveries** page, or comment `/margin review`. The SQLite history also resets when the free instance restarts; the reviews on GitHub are unaffected.

### 4. Create the GitHub App

Go to **GitHub > Settings > Developer settings > GitHub Apps > New GitHub App**.

| Setting | Value |
|---|---|
| Homepage URL | your Render URL |
| Webhook URL | `https://<your-service>.onrender.com/webhook` |
| Webhook secret | the `GITHUB_WEBHOOK_SECRET` from Render |
| Repository permissions | Contents: read, Pull requests: read and write, Checks: read and write, Metadata: read |
| Subscribe to events | Pull request, Issue comment |

Create the app, then:

1. Note the **App ID** and the app's URL slug (the last part of `github.com/apps/<slug>`).
2. Under **Private keys**, generate a key. A `.pem` file downloads.
3. In Render, set `GITHUB_APP_ID` (the numeric App ID, not the Client ID) and `GITHUB_APP_SLUG`. For the key, add the `.pem` file under **Environment > Secret Files** as `github-app.pem`, then set `GITHUB_PRIVATE_KEY_PATH` to `/etc/secrets/github-app.pem`. A key pasted into an ordinary variable often loses its line breaks, which shows up in the logs as `InvalidKeyError: Could not parse the provided public key`.
4. Install the app on a repository from `github.com/apps/<slug>`, open a pull request, and the review appears within a minute.

To see a full review quickly, open a pull request that adds the flawed code from `examples/payments.diff` as real files.

## Configuration

### Server (environment variables)

| Variable | Default | Purpose |
|---|---|---|
| `GITHUB_APP_ID`, `GITHUB_WEBHOOK_SECRET` | | GitHub App credentials |
| `GITHUB_PRIVATE_KEY_PATH` or `GITHUB_PRIVATE_KEY` | | Path to the app's `.pem` key (recommended), or its contents |
| `GITHUB_APP_SLUG` | | Shows an "Install on GitHub" button on the dashboard |
| `GEMINI_API_KEY`, `GROQ_API_KEY` | | Model keys; set one or both |
| `GEMINI_MODEL` | `gemini-flash-latest` | Any Gemini model available to your key |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Any Groq chat model |
| `LLM_PROVIDER_ORDER` | `gemini,groq` | Which provider to try first |
| `MAX_COMMENTS_PER_REVIEW` | `25` | Upper limit on comments per pull request |
| `MAX_FILES_PER_REVIEW` | `40` | Files beyond this are skipped and noted |
| `PUBLIC_BASE_URL` | | Enables "Open in dashboard" links in reviews |
| `PLAYGROUND_ENABLED` | `true` | Turn off the public playground |
| `PLAYGROUND_REQUESTS_PER_HOUR` | `12` | Per-IP limit, protects your free model quota |
| `AUTHOR_NAME`, `AUTHOR_LINKEDIN`, `AUTHOR_GITHUB` | Gideon Zion Swer's details | The "Built by" credit on the site |

### Repository (`.margin.yml`)

Commit this file to the root of a repository to adjust reviews there. Every key is optional.

```yaml
ignore:
  - "docs/**"
  - "migrations/*.py"
min_severity: warning     # info, warning or critical
max_comments: 15
rules: true               # pattern rules on or off
model: true               # model review on or off
instructions: >
  We use SQLAlchemy. Flag raw SQL and any request handler without auth.
```

Lockfiles, minified files, images and `dist/`, `build/`, `vendor/` and `node_modules/` are always skipped.

## API

Interactive docs are at `/api/docs`.

| Method | Path | Description |
|---|---|---|
| `POST` | `/webhook` | GitHub webhook receiver (signature required) |
| `POST` | `/api/review` | Review a pasted diff: `{"diff": "...", "context": "optional PR description"}` |
| `GET` | `/api/reviews` | Recent reviews and totals |
| `GET` | `/api/reviews/{id}` | One review with its findings |
| `GET` | `/health` | Service status and configured providers |

```bash
curl -s -X POST http://localhost:8000/api/review \
  -H "Content-Type: application/json" \
  -d "{\"diff\": $(git diff | python -c 'import json,sys; print(json.dumps(sys.stdin.read()))')}"
```

## Design notes

- **Webhook first, work later.** GitHub expects a reply within 10 seconds, so the handler verifies the signature, queues the review as a background task and returns `202` straight away.
- **One review per run.** All comments go out in a single `POST /pulls/{n}/reviews` call, so the pull request gets one notification instead of twenty.
- **Rules outrank the model** when both flag the same line for the same reason. Rules are precise; the model adds what rules cannot see.
- **No SDKs.** Both model APIs are called over plain HTTPS with `httpx`, which keeps the dependency list short and makes swapping providers a small change.

## Author

Designed and built by **Gideon Zion Swer**, software developer, Shillong, India.

- LinkedIn: [gideon-zion-swer](https://www.linkedin.com/in/gideon-zion-swer-89a84a292/)
- GitHub: [gideonswer](https://github.com/gideonswer)

## Licence

MIT
