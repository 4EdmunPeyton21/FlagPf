# FlagProof

Check the enabled state of feature flags for synthetic users against a self-hosted Flagsmith environment. Each test names a persona, supplies its identity and traits, and declares the expected enabled state for each flag. Use an explicit null identity for anonymous environment evaluation.

## Run locally

From this folder, with Python 3.12 or newer:

```powershell
python -m pip install -e .
flagproof validate flagproof.yaml
$env:FLAGSMITH_API_URL = 'http://localhost:8000'
$env:FLAGSMITH_ENVIRONMENT_KEY = '<your SDK environment key>'
flagproof run --config flagproof.yaml
```

Validation works offline. To exercise the example against Flagsmith, create checkout_v2 disabled in your test environment, then enable it for a segment matching the user_type trait equal to beta. To demonstrate a leak, broaden the segment to include the regular shopper, then rerun. A missing flag fails even when the expectation is false.

The CLI uses the Flagsmith SDK API with X-Environment-Key. It posts synthetic identities and traits to identities/ with transient evaluation and uses flags/ for anonymous requests. Both an instance root and an API URL ending in /api/v1/ are supported. The optional browser section records UI expectations for deliverable three. This release checks flag enabled states only.

Exit codes: 0 means all flag checks passed, 1 means an expectation failed, and 2 means invalid configuration or an evaluation error. An evaluation error takes precedence over a mismatch.

## Demo shop

Run these commands from the project folder in PowerShell. The first command downloads the official Flagsmith Compose configuration at a fixed source revision.

```powershell
Invoke-WebRequest 'https://raw.githubusercontent.com/Flagsmith/flagsmith/91eb6f75a7f2b165086ec6575e835844a938b2be/docker-compose.yml' -OutFile flagsmith-compose.yml
docker compose -p flagproof-demo -f flagsmith-compose.yml up -d
python -m pip install -e ".[demo]"
```

1. Open http://localhost:8000, complete local onboarding, and create a demo project. In its Development environment create a boolean feature named `checkout_v2` with its default **off**.
2. Create a segment named **Checkout preview** with a single condition: trait `country` equals string `IN`. In Development add a segment override enabling `checkout_v2` for Checkout preview. This intentionally broad rule includes both signed-in demo shoppers.
3. Set the two PowerShell environment variables shown above using the Development client SDK key. Run `flagproof run` and look for a regular-shopper leak. Then run `python demo_shop.py` and open http://localhost:8080/checkout. Select a persona and click Switch. Anonymous sees standard checkout. Both signed-in shoppers get express checkout. You can place a simulated order through either flow.
4. In the Flagsmith dashboard edit the segment condition to `user_type` equals string `beta`, replacing the country condition. Refresh regular-shopper checkout to see standard checkout with an order review step. Beta still sees express. Stop the shop with Ctrl+C and repeat `flagproof run` in the same shell. All three cases should pass.

For a direct persona link use `/checkout?persona=regular-shopper`, `beta-shopper`, or `anonymous-visitor` as the persona value. The shop remembers the choice in a cookie and reads current Flagsmith decisions on each checkout request. Run `docker compose -p flagproof-demo -f flagsmith-compose.yml stop` to stop the demo infrastructure.
