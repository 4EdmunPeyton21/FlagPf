# Flag Lens for Flagsmith

See your Flagsmith feature flags where your code reads them.

- **Live lenses**: every `isFeatureEnabled`, `hasFeature`, `getValue` or `getFeatureValue` call (JS, React and Python SDKs) shows the flag's state in each environment.
- **Click to flip**: pick an environment and the flag toggles. Production asks you to confirm first.
- **Drift warning**: `⚠ Staging ≠ Production` when what you tested isn't what users get.
- **Hover**: state and value per environment, with links to the exact flag in your dashboard.
- **Stale flags**: a status bar count of flags in Flagsmith that no code in your workspace reads.

## Connect

Run **Flag Lens: Connect to Flagsmith** from the command palette:

1. Your Flagsmith URL: a self-hosted instance, or `https://api.flagsmith.com` for Flagsmith Cloud.
2. An API token from Account settings > Keys, or an organisation API key entered as `Api-Key <key>`. It's stored in VS Code's encrypted secret storage.
3. Pick the project your code uses.

Lenses refresh when VS Code regains focus, so flips made in the dashboard show up when you come back.

Source and self-hosted demo: https://github.com/AayushJB03/toggle-wars
