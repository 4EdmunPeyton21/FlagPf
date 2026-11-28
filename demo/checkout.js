// Demo app for Flag Lens. Open the demo/ folder with the extension running
// and each flag check below shows its live value from self-hosted Flagsmith.
import Flagsmith from "flagsmith-nodejs";

const flagsmith = new Flagsmith({ environmentKey: process.env.FLAGSMITH_ENV_KEY, apiUrl: "http://localhost:8000/api/v1/" });
const flags = await flagsmith.getEnvironmentFlags();

export function renderCheckout() {
  if (flags.isFeatureEnabled("new_checkout")) {
    return "one-page checkout";
  }
  return "classic three-step checkout";
}

export function theme() {
  return flags.isFeatureEnabled("dark_mode") ? "dark" : "light";
}

export function defaultPlan() {
  return flags.getFeatureValue("pricing_variant") ?? "monthly";
}

export function searchBox() {
  return flags.isFeatureEnabled("beta_search") ? "semantic search" : "keyword search";
}
