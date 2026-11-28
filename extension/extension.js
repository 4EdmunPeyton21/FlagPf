const vscode = require("vscode");
const { findFlags, fetchFlags, toggleFlag, summary, drift, staleFlags, dashboardUrl } = require("./flags");

const CODE_FILES = "**/*.{js,jsx,mjs,cjs,ts,tsx,py}";
let cache; // Promise of the last fetch, cleared on refresh or error

function config() {
  const c = vscode.workspace.getConfiguration("flagLens");
  return { url: c.get("url"), token: c.get("token"), projectId: c.get("projectId") };
}

function load() {
  const p = fetchFlags(config());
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
    const now = await toggleFlag(config(), s);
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
      return [new vscode.CodeLens(lineOf(matches[0]), {
        title: `⚑ Flag Lens: can't reach Flagsmith (${err.message}). Click to retry`,
        command: "flagLens.refresh",
      })];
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
    const cfg = config();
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
    vscode.env.openExternal(vscode.Uri.parse(dashboardUrl(config(), prod)));
  }
}

function activate(context) {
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
    vscode.workspace.onDidSaveTextDocument(() => updateStale(staleItem)),
  );
  updateStale(staleItem);
}

module.exports = { activate, deactivate() {} };
