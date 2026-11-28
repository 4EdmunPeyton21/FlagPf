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
      (byFlag[f.feature.name] ??= [])[i] = { env: env.name, enabled: f.enabled, value: f.feature_state_value };
    }
  }));
  return { envs: envs.map((e) => e.name), byFlag };
}

function summary(states) {
  return states
    .map((s) => `${s.env}: ${s.enabled ? "ON" : "off"}${s.value == null || s.value === "" ? "" : ` (${s.value})`}`)
    .join("  ·  ");
}

module.exports = { findFlags, fetchFlags, summary };
