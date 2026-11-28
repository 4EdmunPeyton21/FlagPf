// Pure logic, no vscode import, so check.mjs can run it with plain Node.

// Flagsmith SDK calls across JS, React and Python clients.
const CALL = /\b(?:hasFeature|isFeatureEnabled|getValue|getFeatureValue|has_feature|is_feature_enabled|get_feature_value)\(\s*["']([\w.-]+)["']/g;

function findFlags(text) {
  return [...text.matchAll(CALL)].map((m) => ({ name: m[1], index: m.index }));
}

// -> { envs: ["Development", ...], byFlag: { flag_name: [{ env, enabled, value }, ...] } }
async function fetchFlags({ url, token, projectId }) {
  const get = async (path, headers) => {
    const res = await fetch(url + path, { headers });
    if (!res.ok) throw new Error(`${path} -> HTTP ${res.status}`);
    return res.json();
  };
  const list = await get(`/api/v1/environments/?project=${projectId}`, { Authorization: `Token ${token}` });
  const envs = list.results ?? list;
  const byFlag = {};
  await Promise.all(envs.map(async (env, i) => {
    for (const f of await get("/api/v1/flags/", { "X-Environment-Key": env.api_key })) {
      (byFlag[f.feature.name] ??= [])[i] = {
        env: env.name, apiKey: env.api_key, featureId: f.feature.id, enabled: f.enabled, value: f.feature_state_value,
      };
    }
  }));
  return { envs: envs.map((e) => e.name), byFlag };
}

// Flip one flag in one environment through the admin API. Returns the new enabled state.
async function toggleFlag({ url, token }, state) {
  const headers = { Authorization: `Token ${token}`, "Content-Type": "application/json" };
  const base = `${url}/api/v1/environments/${state.apiKey}/featurestates/`;
  const res = await fetch(`${base}?feature=${state.featureId}`, { headers });
  if (!res.ok) throw new Error(`featurestates -> HTTP ${res.status}`);
  const [fs] = (await res.json()).results;
  const patch = await fetch(`${base}${fs.id}/`, { method: "PATCH", headers, body: JSON.stringify({ enabled: !fs.enabled }) });
  if (!patch.ok) throw new Error(`toggle -> HTTP ${patch.status}`);
  return !fs.enabled;
}

function summary(states) {
  return states
    .map((s) => `${s.env}: ${s.enabled ? "ON" : "off"}${s.value == null || s.value === "" ? "" : ` (${s.value})`}`)
    .join("  ·  ");
}

// Staging should match Production before a release; anything else is drift worth a warning.
function drift(states) {
  const staging = states.find((s) => /stag/i.test(s.env));
  const prod = states.find((s) => /prod/i.test(s.env));
  return Boolean(staging && prod && (staging.enabled !== prod.enabled || staging.value !== prod.value));
}

// Flags that exist in Flagsmith but nothing in the code reads: candidates for cleanup.
function staleFlags(byFlag, usedNames) {
  const used = new Set(usedNames);
  return Object.keys(byFlag).filter((n) => !used.has(n)).sort();
}

function dashboardUrl({ url, projectId }, state) {
  return `${url}/project/${projectId}/environment/${state.apiKey}/features?feature=${state.featureId}`;
}

module.exports = { findFlags, fetchFlags, toggleFlag, summary, drift, staleFlags, dashboardUrl };
