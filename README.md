<div align="center">

# ⚑ Flag Lens

### See what every feature flag is doing in production, right where your code reads it.

A VS Code extension for **self-hosted Flagsmith**: live flag values above every flag check, flip them per environment, and catch staging/production drift and stale flags before they bite.

<!-- TODO: replace YT_URL with the demo video link once it's uploaded -->
<a href="#-demo"><img alt="Demo" src="https://img.shields.io/badge/Demo-video-FF0000?style=for-the-badge&labelColor=0A0B0D&logo=youtube&logoColor=white" /></a>
<a href="https://www.wemakedevs.org/hackathons/flagsmith"><img alt="Toggle Wars Track 03" src="https://img.shields.io/badge/Toggle_Wars-Track_03%3A_Open_Source_Flagsmith-7B61FF?style=for-the-badge&labelColor=0A0B0D" /></a>
<a href="#-quick-start"><img alt="Run it" src="https://img.shields.io/badge/Run_it-3_commands-7BFFB2?style=for-the-badge&labelColor=0A0B0D" /></a>

<a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/AayushJB03/toggle-wars?style=flat-square&color=64A8F0" /></a>
<img alt="JavaScript" src="https://img.shields.io/badge/JavaScript-F7DF1E?style=flat-square&logo=javascript&logoColor=black" />
<img alt="VS Code" src="https://img.shields.io/badge/VS_Code_Extension-007ACC?style=flat-square&logo=visualstudiocode&logoColor=white" />
<img alt="Flagsmith" src="https://img.shields.io/badge/Flagsmith-self--hosted-7B61FF?style=flat-square" />
<img alt="Docker" src="https://img.shields.io/badge/Docker-2496ED?style=flat-square&logo=docker&logoColor=white" />
<img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-336791?style=flat-square&logo=postgresql&logoColor=white" />

<p>
  <a href="#-how-flagsmith-is-used"><strong>How Flagsmith is used</strong></a>
  &nbsp;·&nbsp;
  <a href="#-architecture">Architecture</a>
  &nbsp;·&nbsp;
  <a href="#-quick-start">Quick start</a>
  &nbsp;·&nbsp;
  <a href="#-build-context--tradeoffs">Tradeoffs</a>
</p>

<img src=".github/assets/hero.png" width="780" alt="Flag Lens in VS Code: each flag check shows its state in Development, Staging and Production, with a drift warning and a stale-flag count in the status bar" />

<sub>Every flag check shows its live state per environment. <code>⚠ Staging ≠ Production</code> flags drift; the status bar counts stale flags.</sub>

</div>

## 🎬 Demo

<!-- TODO: replace with the clickable YouTube poster once the demo video is uploaded:
<a href="https://www.youtube.com/watch?v=VIDEO_ID">
  <img src="https://img.youtube.com/vi/VIDEO_ID/maxresdefault.jpg" width="780" alt="Watch the demo" />
</a>
-->

> [!NOTE]
> Demo video coming soon. It walks through live lenses, flipping a flag in Production from the editor, the dashboard updating, drift detection and stale-flag cleanup.

## 🧭 The Problem

You're reviewing `if (flags.isFeatureEnabled("new_checkout"))`. Is that branch live for users right now? Is it on in staging but off in production? Is the flag even still used anywhere?

Today that means leaving the editor, logging into the Flagsmith dashboard, picking an environment, finding the flag, and repeating it for every environment. The flag's real state lives in one tool, and the code that depends on it lives in another.

> **Flag Lens brings the flag's live state to the line of code that reads it, for every environment at once.**

## ✨ What it does

<table>
<tr>
<td valign="top" width="33%">

### ⚑ Live lenses
Every `isFeatureEnabled`, `hasFeature`, `getValue` and `getFeatureValue` call (JS, React and Python SDKs) shows the flag's state and value in **each environment**, straight from your Flagsmith.

</td>
<td valign="top" width="33%">

### 🔁 Click to flip
Click a lens, pick an environment, and the flag toggles through the Flagsmith API. **Production asks you to confirm** before anything changes.

</td>
<td valign="top" width="33%">

### ⚠ Drift warning
`⚠ Staging ≠ Production` appears when what you tested isn't what users get: different state or different value.

</td>
</tr>
<tr>
<td valign="top">

### 🔍 Hover detail
Hover a flag name for a table of state and value per environment, with links that open **the exact flag** in the dashboard.

</td>
<td valign="top">

### 🗑 Stale flags
A status bar count of flags that exist in Flagsmith but no code in your workspace reads. Click to review each one in the dashboard.

</td>
<td valign="top">

### 🔌 Connect anywhere
**Flag Lens: Connect to Flagsmith** works with any self-hosted instance or Flagsmith Cloud. The token is kept in VS Code's encrypted secret storage.

</td>
</tr>
</table>

Lenses refresh whenever VS Code regains focus, so a flip made in the dashboard is already there when you come back to the editor.

<img src=".github/assets/dashboard.png" width="780" alt="Picking a stale flag in VS Code opens it directly in the self-hosted Flagsmith dashboard" />

<sub>Picking <code>legacy_banner</code> from the stale-flag list opens it in the self-hosted dashboard, ready to clean up.</sub>

## 🧩 How Flagsmith is used

Flagsmith is the whole data source. The project runs **Flagsmith itself, self-hosted** with Docker, and the extension reads and writes it over the Flagsmith REST API.

| What | Flagsmith API | Used for |
| :-- | :-- | :-- |
| List projects | `GET /api/v1/projects/` | The Connect command's project picker |
| List environments | `GET /api/v1/environments/?project=<id>` | Finding every environment and its key |
| Read flags per environment | `GET /api/v1/flags/` with `X-Environment-Key` | Lens values, hover table, drift and stale detection |
| Flip a flag | `GET` + `PATCH /api/v1/environments/<key>/featurestates/<id>/` | Click-to-flip from the lens |
| Open a flag | `/project/<id>/environment/<key>/features?feature=<id>` | Hover links and the stale-flag picker |

Auth works with a user token or an **organisation API key** (enter it as `Api-Key <key>`); both were tested against the self-hosted instance.

`seed.mjs` uses the same API to build a demo project from scratch: it signs up a local test user, creates the `toggle-wars-demo` project with Development, Staging and Production, and seeds five flags, one deliberately drifting (`new_checkout`) and one deliberately unused (`legacy_banner`).

## 🏗 Architecture

```mermaid
flowchart LR
  code["Your code<br/>isFeatureEnabled(...)"]:::vscode
  ext["Flag Lens<br/>VS Code extension"]:::vscode
  api["Flagsmith API<br/>self-hosted :8000"]:::fs
  db[("PostgreSQL")]:::fs
  dash["Flagsmith dashboard"]:::fs

  code -- "scan for flag calls" --> ext
  ext -- "environments + flags per env" --> api
  ext -- "PATCH featurestate (flip)" --> api
  ext -- "open exact flag" --> dash
  api --> db
  dash --> api

  classDef vscode fill:#007ACC,stroke:#005A9E,color:#fff
  classDef fs fill:#7B61FF,stroke:#5A43D6,color:#fff
```

<details>
<summary><b>How a lens gets drawn</b></summary>

1. A file opens. `flags.js` finds Flagsmith SDK calls with string-literal flag names.
2. The extension lists the project's environments, then calls `/api/v1/flags/` once per environment with that environment's key, in parallel.
3. Results are cached per window. Each call gets a CodeLens showing its state per environment, plus `⚠` when Staging and Production differ.
4. Clicking a lens flips the flag in the chosen environment and clears the cache, so every lens redraws.
5. Separately, the workspace is scanned for flag names. Any Flagsmith flag not referenced in the workspace counts as stale.

</details>

## 🧰 Tech stack

| Layer | What | Why |
| :-- | :-- | :-- |
| Feature flags | **Flagsmith**, self-hosted (`flagsmith/flagsmith` image) | The open-source flag platform this is built around |
| Database | PostgreSQL 15 | Flagsmith's store, run by Docker Compose |
| Editor | VS Code Extension API (CodeLens, Hover, StatusBar, SecretStorage) | Shows flag state where the code is |
| Language | Plain JavaScript, Node 18+ `fetch` | No build step, no runtime dependencies: an 8 KB `.vsix` |
| Packaging | `@vscode/vsce` | One-file install |

## 🚀 Quick start

**Prerequisites:** Docker, Node 18+, VS Code.

```bash
git clone https://github.com/AayushJB03/toggle-wars.git
cd toggle-wars

docker compose up -d   # self-hosted Flagsmith + Postgres on http://localhost:8000
node seed.mjs          # demo project, 3 environments, 5 flags; configures demo/
code --extensionDevelopmentPath=./extension ./demo
```

Open `demo/checkout.js`: every flag check now shows its live value. Click a lens to flip a flag.

<details>
<summary><b>Log in to the dashboard</b></summary>

Open http://localhost:8000 and log in as the seeded test user. The email and password are the `ADMIN_EMAIL` / `ADMIN_PASSWORD` defaults at the top of [`seed.mjs`](seed.mjs) (override them with environment variables before seeding). Don't sign up a new account: it starts empty and won't see the demo project.

</details>

<details>
<summary><b>Install the extension for real (.vsix)</b></summary>

```bash
cd extension
npx @vscode/vsce package --no-dependencies   # builds flag-lens-0.1.0.vsix
code --install-extension flag-lens-0.1.0.vsix
```

Then, in any project, run **Flag Lens: Connect to Flagsmith** from the command palette: enter your Flagsmith URL, an API token (or `Api-Key <org key>`), and pick a project.

</details>

<details>
<summary><b>Run the check</b></summary>

```bash
node extension/check.mjs
```

It runs against the live instance and checks flag-call parsing, the per-environment fetch, project listing, a rejected token, drift and stale detection, the dashboard link, and a real toggle round-trip that restores the original state.

</details>

<details>
<summary><b>Repository layout</b></summary>

```
toggle-wars/
├── docker-compose.yml     # self-hosted Flagsmith + Postgres
├── seed.mjs               # demo user, project, environments, flags (re-runnable)
├── demo/
│   └── checkout.js        # sample app reading 4 of the 5 flags
└── extension/
    ├── package.json       # commands, settings, activation
    ├── extension.js       # VS Code glue: lenses, hover, toggle, stale, connect
    ├── flags.js           # pure logic: parse, fetch, toggle, drift, stale
    └── check.mjs          # live check against the instance
```

</details>

## 👤 Team

<table>
<tr>
<td align="center" valign="top" width="160">
<img src="https://github.com/AayushJB03.png?size=120" width="96" style="border-radius:50%" alt="AayushJB03" /><br/>
<b>AayushJB03</b><br/>
<sub>Solo build: everything</sub><br/>
<a href="https://github.com/AayushJB03">GitHub</a>
</td>
</tr>
</table>

## 📋 Event

| | |
| :-- | :-- |
| **Event** | [Toggle Wars: The Flagsmith Experimentation Hackathon](https://www.wemakedevs.org/hackathons/flagsmith) by WeMakeDevs |
| **Dates** | Nov&nbsp;26&ndash;29, 2026 · online |
| **Track** | Track 03: Build on Open Source Flagsmith |

## ⚖ Build context & tradeoffs

Built during a hackathon, so some corners are deliberately cut:

- **Flag detection is a regex** over SDK method names with string-literal flag names. Flags read through variables or wrapper functions aren't detected.
- **Drift compares environments named like "staging" and "production".** Projects with other naming get no drift warning.
- **Flipping is on/off only.** Values, segment overrides and identity overrides are shown, not edited.
- **Stale detection scans up to 2,000 JS/TS/Python files** in the open workspace. A flag used only in another repo shows as stale.
- **Not on the Marketplace yet.** Install from the `.vsix` for now.

## 🔭 What's next

- Publish to the VS Code Marketplace and Open VSX.
- Show multivariate weightings and Flagsmith Experimentation results in the hover.
- Archive a stale flag from the picker, with confirmation.
- Configurable environment roles for drift, beyond the "staging"/"production" naming.

## 📄 License

[MIT](LICENSE)

<div align="center">

<sub>Built at <a href="https://www.wemakedevs.org/hackathons/flagsmith">Toggle Wars</a> on self-hosted Flagsmith · <a href="#-flag-lens">↑ back to top</a></sub>

</div>
