// Seeds the local self-hosted Flagsmith with a demo project. Run: node seed.mjs
// Needs: docker compose up -d. Creates the local test user on first run.
import { mkdirSync, writeFileSync } from "node:fs";

const URL = process.env.FLAGSMITH_URL ?? "http://localhost:8000";
const EMAIL = process.env.ADMIN_EMAIL ?? "admin@example.com";
const PASSWORD = process.env.ADMIN_PASSWORD ?? "toggle-wars-dev";
const PROJECT = "toggle-wars-demo";
const ENVS = ["Development", "Staging", "Production"];
// name -> enabled per env [dev, staging, prod], optional value
const FLAGS = {
  new_checkout: { on: [true, true, false] }, // drifts: on in staging, off in prod
  dark_mode: { on: [true, true, true] },
  beta_search: { on: [true, false, false] },
  pricing_variant: { on: [true, true, true], value: "annual" },
  legacy_banner: { on: [false, false, false] }, // not referenced in code -> stale
};

let token;
async function api(method, path, body) {
  const res = await fetch(URL + path, {
    method,
    headers: { "Content-Type": "application/json", ...(token && { Authorization: `Token ${token}` }) },
    body: body && JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${method} ${path} -> ${res.status} ${await res.text()}`);
  return res.status === 204 ? null : res.json();
}

// First run: sign the local test user up. Later runs: log in.
token = await api("POST", "/api/v1/auth/login/", { email: EMAIL, password: PASSWORD })
  .catch(() => api("POST", "/api/v1/auth/users/", {
    email: EMAIL, password: PASSWORD, re_password: PASSWORD, first_name: "Admin", last_name: "Dev",
  }))
  .then((r) => r.key ?? r.auth_token);
if (!token) throw new Error("Could not log in or sign up");

const projects = await api("GET", "/api/v1/projects/");
let project = projects.find((p) => p.name === PROJECT);
if (project) console.log(`"${PROJECT}" already exists, nothing to seed.`);
else project = await seed();

// Point the Flag Lens extension at this instance when demo/ is opened (git-ignored: holds a token).
mkdirSync("demo/.vscode", { recursive: true });
writeFileSync("demo/.vscode/settings.json", JSON.stringify({
  "flagLens.url": URL, "flagLens.token": token, "flagLens.projectId": project.id,
}, null, 2));
console.log("Wrote demo/.vscode/settings.json");

// No process.exit(): on Windows it crashes Node while fetch sockets are still open.
async function seed() {
const orgs = await api("GET", "/api/v1/organisations/");
const org = orgs.results?.[0] ?? (await api("POST", "/api/v1/organisations/", { name: "Toggle Wars" }));
const project = await api("POST", "/api/v1/projects/", { name: PROJECT, organisation: org.id });

const existing = (await api("GET", `/api/v1/environments/?project=${project.id}`)).results ?? [];
const envs = [];
for (const name of ENVS) {
  envs.push(existing.find((e) => e.name === name) ?? (await api("POST", "/api/v1/environments/", { name, project: project.id })));
}

for (const [name, { on, value }] of Object.entries(FLAGS)) {
  const feature = await api("POST", `/api/v1/projects/${project.id}/features/`, {
    name, default_enabled: false, ...(value && { initial_value: value }),
  });
  for (const [i, env] of envs.entries()) {
    const [fs] = (await api("GET", `/api/v1/environments/${env.api_key}/featurestates/?feature=${feature.id}`)).results;
    await api("PATCH", `/api/v1/environments/${env.api_key}/featurestates/${fs.id}/`, { enabled: on[i] });
  }
}

console.log(`Seeded "${PROJECT}" (id ${project.id}) with ${Object.keys(FLAGS).length} flags:`);
for (const e of envs) console.log(`  ${e.name.padEnd(12)} client key ${e.api_key}`);
return project;
}
