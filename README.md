# FlagProof

**Pre-flight rollout proof, root-cause attribution, drift diffing, multivariate split auditing, and live webhook guardrails for self-hosted Flagsmith.**

Built for **Toggle Wars: Track 03 (Build on Open Source Flagsmith)**. Most feature-flag tools only *view* or *toggle* flags. **FlagProof** proves how your Flagsmith rules actually behave for synthetic personas and in a real Chromium browser *before* (and *immediately when*) a change hits users.

## What Makes FlagProof Different

1. **One-Command Self-Hosted Sandbox (`docker compose` + `flagproof bootstrap`)**
   Spins up self-hosted Flagsmith + Postgres and seeds projects, `Development`/`Staging`/`Production` environments, boolean + remote config + multivariate flags, segments, and webhooks automatically—no manual clicking through onboarding.
2. **Root-Cause Rule Attribution + Environment Drift Diff (`flagproof diff`)**
   Instead of just saying `expected=False actual=True`, FlagProof evaluates Flagsmith's `/api/v1/environment-document/` (or Admin API snapshots) to pinpoint *which exact segment rule or identity override* caused a leak, and computes a Staging vs Production blast-radius matrix before promotion.
3. **Zero-Code-Change Browser Intercept & Chaos Resilience (`--intercept`, `--chaos`)**
   Use Playwright route interception (`--intercept`) plus per-persona headers/cookies/localStorage to test **unmodified** Flagsmith apps without `?persona=` query hacks. Add `--chaos` to simulate Flagsmith returning HTTP `503` and prove your app degrades safely without crashing.
4. **Live Webhook Guardrail + Auto-Revert (`flagproof webhook --auto-revert`)**
   Listens for Flagsmith `FLAG_UPDATED` webhooks (with HMAC signature verification), immediately runs FlagProof + Chromium checks on every dashboard edit, serves a live proof feed, and can automatically revert leaking changes via the Flagsmith Management API.
5. **Multivariate Split Auditor + Contract Scaffolder (`audit-split`, `init`, Coverage %)**
   Empirically tests `N` transient identities (`flagproof audit-split`) to verify A/B experiment traffic weights and deterministic bucketing before launching experiments, scans your codebase for Flagsmith SDK calls to score **Flag Coverage %**, and ships a drop-in GitHub Composite Action (`action.yml`).

## Quick Start (Self-Hosted Flagsmith in 3 Commands)

From this directory with Docker and Python 3.12+:

```powershell
python -m pip install -e ".[demo,browser]"
python -m playwright install chromium
docker compose up -d
flagproof bootstrap --leak
```

Load the generated `.env.flagproof` variables, start the demo shop, and run FlagProof:

```powershell
Get-Content .env.flagproof | ForEach-Object { $k, $v = $_ -split '=', 2; Set-Item "Env:$k" $v }
Start-Process python demo_shop.py
flagproof run --browser --compare-env staging:production
```

Open the generated `flagproof-reports/.../index.html` to see:
- `ROLLOUT LEAK` on `regular-shopper` with **Root Cause** (`Segment 'Checkout preview' (priority 0) matched [country EQUAL 'IN']`)
- Chromium failure screenshots + Playwright trace ZIPs
- **Environment Drift Matrix** (`Staging vs Production`) and **Codebase Flag Coverage %**

Re-seed with the fixed rule (`user_type == beta`) and verify everything turns green:

```powershell
flagproof bootstrap
flagproof run --browser
```

## Advanced Commands

### 1. Zero-Code-Change Browser Intercept & Chaos Mode
Test the unmodified client-side Flagsmith checkout (`/client-checkout`) with Playwright network interception and HTTP `503` outage simulation:

```powershell
flagproof run --config flagproof.advanced.yaml --browser --intercept --chaos
```

### 2. Staging vs Production Blast-Radius Diff
```powershell
flagproof diff --from-env staging --to-env production --fail-on-drift --report-dir flagproof-reports
```

### 3. Multivariate & Experimentation Split Audit
Verify deterministic 50/50 bucketing across 200 transient identities before running an Experiment:

```powershell
flagproof audit-split checkout_layout --samples 200 --expect compact=50,stepped=50 --tolerance 12 --report-dir flagproof-reports
```

### 4. Live Webhook Guardrail with Auto-Revert & Slack/Discord Alerts
```powershell
flagproof webhook --port 8090 --browser --auto-revert --notify-url https://hooks.slack.com/services/...
```
Register `http://host.docker.internal:8090/webhook` in Flagsmith (or pass `--webhook-url` to `flagproof bootstrap`), edit a segment in the Flagsmith UI, and watch `http://127.0.0.1:8090/` auto-refresh every 2 seconds, catch leaks, and roll them back automatically.

### 5. Pre-Flight Diagnostics, One-Command Demo & SARIF IDE Diagnostics
```powershell
flagproof doctor
flagproof demo
flagproof run --browser --sarif flagproof.sarif
```

### 6. Auto-Scaffold a Contract from Existing Code + Flagsmith
```powershell
flagproof init --environment-key $env:FLAGSMITH_ENVIRONMENT_KEY --output flagproof.generated.yaml
```

## Reuse in Any Repository (GitHub Action)

```yaml
- uses: 4EdmunPeyton21/FlagPf@flagproof-deliverable-1
  with:
    config: flagproof.yaml
    browser: "true"
    intercept: "true"
    chaos: "true"
    compare-env: staging:production
    flagsmith-api-url: ${{ vars.FLAGSMITH_API_URL }}
    flagsmith-environment-key: ${{ secrets.FLAGSMITH_ENVIRONMENT_KEY }}
```

## Running the Test Suite

```powershell
python -m unittest discover -s tests -v
```
