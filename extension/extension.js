const vscode = require("vscode");
const { findFlags, fetchFlags, summary } = require("./flags");

let cache; // Promise of the last fetch, cleared on refresh or error

function load() {
  const c = vscode.workspace.getConfiguration("flagLens");
  cache = fetchFlags({ url: c.get("url"), token: c.get("token"), projectId: c.get("projectId") });
  return cache;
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
        return new vscode.CodeLens(lineOf(m), {
          title: states ? `⚑ ${m.name}   ${summary(states)}` : `⚑ ${m.name}   not found in Flagsmith`,
          command: "",
        });
      });
    },
  };

  context.subscriptions.push(
    vscode.languages.registerCodeLensProvider({ scheme: "file" }, provider),
    vscode.commands.registerCommand("flagLens.refresh", () => { cache = undefined; changed.fire(); }),
  );
}

module.exports = { activate, deactivate() {} };
