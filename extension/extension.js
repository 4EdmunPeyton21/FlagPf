const vscode = require("vscode");
const { findFlags, fetchFlags, toggleFlag, summary } = require("./flags");

let cache; // Promise of the last fetch, cleared on refresh or error

function config() {
  const c = vscode.workspace.getConfiguration("flagLens");
  return { url: c.get("url"), token: c.get("token"), projectId: c.get("projectId") };
}

function load() {
  cache = fetchFlags(config());
  return cache;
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

function activate(context) {
  const changed = new vscode.EventEmitter();

  const provider = {
    onDidChangeCodeLenses: changed.event,
    async provideCodeLenses(doc) {
      const matches = findFlags(doc.getText());
      if (!matches.length) return [];
      const lineOf = (m) => doc.lineAt(doc.positionAt(m.index).line).range;
      let data;
      try {
        data = await (cache ?? load());
      } catch (err) {
        cache = undefined;
        return [new vscode.CodeLens(lineOf(matches[0]), {
          title: `⚑ Flag Lens: can't reach Flagsmith (${err.message}). Click to retry`,
          command: "flagLens.refresh",
        })];
      }
      return matches.map((m) => {
        const states = data.byFlag[m.name];
        if (!states) return new vscode.CodeLens(lineOf(m), { title: `⚑ ${m.name}   not found in Flagsmith`, command: "" });
        return new vscode.CodeLens(lineOf(m), {
          title: `⚑ ${m.name}   ${summary(states)}`,
          tooltip: "Click to flip this flag in an environment",
          command: "flagLens.toggle",
          arguments: [m.name, states],
        });
      });
    },
  };

  const refresh = () => { cache = undefined; changed.fire(); };
  context.subscriptions.push(
    vscode.languages.registerCodeLensProvider({ scheme: "file" }, provider),
    vscode.commands.registerCommand("flagLens.refresh", refresh),
    vscode.commands.registerCommand("flagLens.toggle", (name, states) => toggle(name, states, refresh)),
  );
}

module.exports = { activate, deactivate() {} };
