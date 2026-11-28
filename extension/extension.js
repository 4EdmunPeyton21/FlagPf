const vscode = require("vscode");
const { findFlags, listProjects, fetchFlags, toggleFlag, summary, drift, staleFlags, dashboardUrl } = require("./flags");

const CODE_FILES = "**/*.{js,jsx,mjs,cjs,ts,tsx,py}";
const SECRET = "flagLens.token";
let cache; // Promise of the last fetch, cleared on refresh or error
let secrets; // context.secrets: the Connect command keeps the token here, encrypted by VS Code

// Token from secret storage (Connect command), falling back to the flagLens.token setting.
async function config() {
  const c = vscode.workspace.getConfiguration("flagLens");
  const token = (await secrets.get(SECRET)) || c.get("token");
  return { url: c.get("url").replace(/\/+$/, ""), token, projectId: c.get("projectId") };
}

class NotConnected extends Error {}

function load() {
  const p = config().then((cfg) => {
    if (!cfg.token || !cfg.projectId) throw new NotConnected("not connected");
    return fetchFlags(cfg);
  });
  p.catch(() => { if (cache === p) cache = undefined; }); // retry on next use, don't clobber a newer fetch
  cache = p;
  return p;
}

// Lens click: pick an environment, confirm if it's production, flip the flag.
async function toggle(name, states, refresh) {
  const pick = await vscode.window.showQuickPick(
    states.map((s) => ({
      label: `${s.env}: ${s.enabled ? "ON" : "off"}  →  turn ${s.enabled ? "off" : "ON"}`,
      state: s,
    })),
    { title: `Flip ${name} in which environment?` },
  );
  if (!pick) return;
  const s = pick.state;
  if (/prod/i.test(s.env)) {
    const ok = await vscode.window.showWarningMessage(
      `Turn ${s.enabled ? "OFF" : "ON"} "${name}" in ${s.env}? Real users see this immediately.`,
      { modal: true },
      "Flip it",
    );
    if (ok !== "Flip it") return;
  }
  try {
    const now = await toggleFlag(await config(), s);
    vscode.window.showInformationMessage(`⚑ ${name} is now ${now ? "ON" : "off"} in ${s.env}`);
  } catch (err) {
    vscode.window.showErrorMessage(`Flag Lens: couldn't flip ${name} (${err.message})`);
  }
  refresh();
}

const lensProvider = (changed) => ({
  onDidChangeCodeLenses: changed.event,
  async provideCodeLenses(doc) {
    const matches = findFlags(doc.getText());
    if (!matches.length) return [];
    const lineOf = (m) => doc.lineAt(doc.positionAt(m.index).line).range;
    let data;
    try {
      data = await (cache ?? load());
    } catch (err) {
      const notConnected = err instanceof NotConnected;
      return [new vscode.CodeLens(lineOf(matches[0]), notConnected
        ? { title: "⚑ Flag Lens: connect to your Flagsmith to see live flag values", command: "flagLens.connect" }
        : { title: `⚑ Flag Lens: can't reach Flagsmith (${err.message}). Click to retry`, command: "flagLens.refresh" })];
    }
    return matches.map((m) => {
      const states = data.byFlag[m.name];
      if (!states) return new vscode.CodeLens(lineOf(m), { title: `⚑ ${m.name}   not found in Flagsmith`, command: "" });
      return new vscode.CodeLens(lineOf(m), {
        title: `⚑ ${m.name}   ${summary(states)}${drift(states) ? "   ⚠ Staging ≠ Production" : ""}`,
        tooltip: "Click to flip this flag in an environment",
        command: "flagLens.toggle",
        arguments: [m.name, states],
      });
    });
  },
});

const hoverProvider = {
  async provideHover(doc, pos) {
    const range = doc.getWordRangeAtPosition(pos, /[\w.-]+/);
    if (!range) return;
    const name = doc.getText(range);
    if (!findFlags(doc.lineAt(pos.line).text).some((m) => m.name === name)) return;
    const data = await (cache ?? load()).catch(() => null);
    const states = data?.byFlag[name];
    if (!states) return;
    const cfg = await config();
    const md = new vscode.MarkdownString(`**⚑ ${name}**\n\n| Environment | State | Value | |\n|---|---|---|---|\n`);
    for (const s of states) {
      md.appendMarkdown(`| ${s.env} | ${s.enabled ? "✅ ON" : "⬜ off"} | ${s.value ?? "–"} | [open](${dashboardUrl(cfg, s)}) |\n`);
    }
    if (drift(states)) md.appendMarkdown("\n⚠ **Staging and Production differ.** What you tested isn't what users get.\n");
    md.appendMarkdown("\nClick the lens above the line to flip it.");
    return new vscode.Hover(md, range);
  },
};

// Status bar count of flags in Flagsmith that no code file reads.
async function updateStale(item) {
  try {
    const data = await (cache ?? load());
    const used = [];
    for (const uri of await vscode.workspace.findFiles(CODE_FILES, "**/node_modules/**", 2000)) {
      const text = Buffer.from(await vscode.workspace.fs.readFile(uri)).toString("utf8");
      used.push(...findFlags(text).map((m) => m.name));
    }
    const stale = staleFlags(data.byFlag, used);
    item.text = `$(trash) ${stale.length} stale flag${stale.length === 1 ? "" : "s"}`;
    item.tooltip = "Flags in Flagsmith that nothing in this workspace reads. Click to review.";
    item.stale = stale.map((n) => ({ name: n, states: data.byFlag[n] }));
    stale.length ? item.show() : item.hide();
  } catch {
    item.hide();
  }
}

async function showStale(item) {
  const pick = await vscode.window.showQuickPick(
    (item.stale ?? []).map((f) => ({ label: `⚑ ${f.name}`, detail: summary(f.states), flag: f })),
    { title: "Stale flags: not referenced anywhere in this workspace. Pick one to open it in Flagsmith." },
  );
  if (pick) {
    const prod = pick.flag.states.find((s) => /prod/i.test(s.env)) ?? pick.flag.states.at(-1);
    vscode.env.openExternal(vscode.Uri.parse(dashboardUrl(await config(), prod)));
  }
}

// Point Flag Lens at any Flagsmith (Cloud or self-hosted): URL, token, then pick a project.
async function connect(refresh) {
  const c = vscode.workspace.getConfiguration("flagLens");
  const url = await vscode.window.showInputBox({
    title: "Flag Lens: Flagsmith URL (1/3)",
    value: c.get("url"),
    prompt: "Your self-hosted instance, or https://api.flagsmith.com for Flagsmith Cloud",
    ignoreFocusOut: true,
  });
  if (!url) return;
  const token = await vscode.window.showInputBox({
    title: "Flag Lens: API token (2/3)",
    prompt: "Account settings > Keys. For an organisation API key, enter it as: Api-Key <key>",
    password: true,
    ignoreFocusOut: true,
  });
  if (!token) return;
  const cfg = { url: url.trim().replace(/\/+$/, ""), token: token.trim() };
  let projects;
  try {
    projects = await listProjects(cfg);
  } catch (err) {
    vscode.window.showErrorMessage(`Flag Lens: couldn't sign in to ${cfg.url} (${err.message})`);
    return;
  }
  if (!projects.length) return vscode.window.showWarningMessage("Flag Lens: that token can't see any projects.");
  const pick = await vscode.window.showQuickPick(
    projects.map((p) => ({ label: p.name, description: `id ${p.id}`, id: p.id })),
    { title: "Flag Lens: which project does this code use? (3/3)", ignoreFocusOut: true },
  );
  if (!pick) return;
  const target = vscode.workspace.workspaceFolders ? vscode.ConfigurationTarget.Workspace : vscode.ConfigurationTarget.Global;
  await secrets.store(SECRET, cfg.token);
  await c.update("url", cfg.url, target);
  await c.update("projectId", pick.id, target);
  vscode.window.showInformationMessage(`⚑ Flag Lens connected to "${pick.label}"`);
  refresh();
}

function activate(context) {
  secrets = context.secrets;
  const changed = new vscode.EventEmitter();
  const staleItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
  staleItem.command = "flagLens.showStale";

  const refresh = () => { cache = undefined; changed.fire(); updateStale(staleItem); };
  const files = { scheme: "file" };

  context.subscriptions.push(
    staleItem,
    vscode.languages.registerCodeLensProvider(files, lensProvider(changed)),
    vscode.languages.registerHoverProvider(files, hoverProvider),
    vscode.commands.registerCommand("flagLens.refresh", refresh),
    vscode.commands.registerCommand("flagLens.toggle", (name, states) => toggle(name, states, refresh)),
    vscode.commands.registerCommand("flagLens.showStale", () => showStale(staleItem)),
    vscode.commands.registerCommand("flagLens.connect", () => connect(refresh)),
    vscode.workspace.onDidSaveTextDocument(() => updateStale(staleItem)),
    // Someone flipped a flag in the dashboard? Coming back to VS Code shows it.
    vscode.window.onDidChangeWindowState((s) => s.focused && refresh()),
    vscode.workspace.onDidChangeConfiguration((e) => e.affectsConfiguration("flagLens") && refresh()),
  );
  updateStale(staleItem);
}

module.exports = { activate, deactivate() {} };
