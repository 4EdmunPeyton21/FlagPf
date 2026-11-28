// Smallest check that fails if parsing or the live fetch breaks.
// Run from repo root after `docker compose up -d && node seed.mjs`: node extension/check.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
const { findFlags, listProjects, fetchFlags, toggleFlag, summary, drift, staleFlags, dashboardUrl, authHeader } = createRequire(import.meta.url)("./flags.js");

assert.equal(authHeader("abc"), "Token abc");
assert.equal(authHeader("Api-Key ser.abc"), "Api-Key ser.abc");

const names = findFlags(`
  flagsmith.hasFeature("a"); flags.isFeatureEnabled('b'); flags.getFeatureValue("c-d");
  flags.is_feature_enabled("e_f"); notAFlag("x"); hasFeature(variable);
`).map((m) => m.name);
assert.deepEqual(names, ["a", "b", "c-d", "e_f"]);

const demo = findFlags(readFileSync("demo/checkout.js", "utf8")).map((m) => m.name);
assert.deepEqual(demo, ["new_checkout", "dark_mode", "pricing_variant", "beta_search"]);

const s = JSON.parse(readFileSync("demo/.vscode/settings.json", "utf8"));
const cfg = { url: s["flagLens.url"], token: s["flagLens.token"], projectId: s["flagLens.projectId"] };
assert.ok((await listProjects(cfg)).some((p) => p.id === cfg.projectId && p.name === "toggle-wars-demo"));
await assert.rejects(listProjects({ url: cfg.url, token: "wrong" }), /HTTP 401/);
const data = await fetchFlags(cfg);
assert.deepEqual(data.envs, ["Development", "Staging", "Production"]);
assert.deepEqual(data.byFlag.new_checkout.map((x) => x.enabled), [true, true, false]);
assert.equal(data.byFlag.pricing_variant[2].value, "annual");

// Drift = Staging and Production disagree; stale = in Flagsmith but not in code.
assert.equal(drift(data.byFlag.new_checkout), true);
assert.equal(drift(data.byFlag.dark_mode), false);
assert.equal(drift(data.byFlag.pricing_variant), false);
assert.deepEqual(staleFlags(data.byFlag, demo), ["legacy_banner"]);
const link = dashboardUrl(cfg, data.byFlag.dark_mode[2]);
assert.equal((await fetch(link)).status, 200, `dashboard link should load: ${link}`);

// Toggle round-trip: flip beta_search in Staging, read it back, flip it back.
const staging = data.byFlag.beta_search[1];
assert.equal(await toggleFlag(cfg, staging), !staging.enabled);
assert.equal((await fetchFlags(cfg)).byFlag.beta_search[1].enabled, !staging.enabled);
await toggleFlag(cfg, staging);
assert.equal((await fetchFlags(cfg)).byFlag.beta_search[1].enabled, staging.enabled);

console.log("ok");
for (const n of demo) console.log(`  ⚑ ${n}   ${summary(data.byFlag[n])}`);
