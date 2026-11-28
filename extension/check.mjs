// Smallest check that fails if parsing or the live fetch breaks.
// Run from repo root after `docker compose up -d && node seed.mjs`: node extension/check.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
const { findFlags, fetchFlags, summary } = createRequire(import.meta.url)("./flags.js");

const names = findFlags(`
  flagsmith.hasFeature("a"); flags.isFeatureEnabled('b'); flags.getFeatureValue("c-d");
  flags.is_feature_enabled("e_f"); notAFlag("x"); hasFeature(variable);
`).map((m) => m.name);
assert.deepEqual(names, ["a", "b", "c-d", "e_f"]);

const demo = findFlags(readFileSync("demo/checkout.js", "utf8")).map((m) => m.name);
assert.deepEqual(demo, ["new_checkout", "dark_mode", "pricing_variant", "beta_search"]);

const s = JSON.parse(readFileSync("demo/.vscode/settings.json", "utf8"));
const data = await fetchFlags({ url: s["flagLens.url"], token: s["flagLens.token"], projectId: s["flagLens.projectId"] });
assert.deepEqual(data.envs, ["Development", "Staging", "Production"]);
assert.deepEqual(data.byFlag.new_checkout.map((x) => x.enabled), [true, true, false]);
assert.equal(data.byFlag.pricing_variant[2].value, "annual");

console.log("ok");
for (const n of demo) console.log(`  ⚑ ${n}   ${summary(data.byFlag[n])}`);
