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
