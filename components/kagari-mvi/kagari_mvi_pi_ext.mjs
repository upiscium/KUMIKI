// KAGARI's only Pi extension (#433). `-ne -e <this file>` loads nothing else.
// Every tool call is judged by kagari_mvi_pi_hook.py (the ledger rules of the Claude path).
// Anything but a clear `{"block": false}` blocks the call, an exception included.
// @CONFIG@ is replaced by the runner with {python, hook, grants, audit, worktree} (JSON).
import { execFileSync } from "node:child_process";

const CONFIG = @CONFIG@;

export default function (pi) {
  pi.on("tool_call", async (event) => {
    try {
      const out = execFileSync(
        CONFIG.python,
        [CONFIG.hook, CONFIG.grants, CONFIG.audit, CONFIG.worktree],
        { input: JSON.stringify({ toolName: event.toolName, input: event.input }), encoding: "utf8", timeout: 30000 },
      );
      const answer = JSON.parse(out);
      if (answer.block === false) return undefined;
      return { block: true, reason: String(answer.reason || "blocked by the KAGARI ledger") };
    } catch (error) {
      return { block: true, reason: "the KAGARI guard failed: " + String(error && error.message || error).slice(0, 200) };
    }
  });
}
