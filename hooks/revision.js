import { readFileSync, renameSync, rmSync } from "node:fs";
import { join } from "node:path";
import { json } from "node:stream/consumers";
var input = await json(process.stdin).catch(() => null), agy = input?.hookEventName === "PreInvocation" || input?.hookEventName === "PostInvocation" || "conversationId" in (input ?? {}) && !("session_id" in (input ?? {}));
function quiet() {
  if (agy)
    console.log("{}");
  process.exit(0);
}
var file = join(process.env.CLAUDE_PROJECT_DIR || input?.cwd || input?.workspacePaths?.[0] || ".", "paprika-loop", ".revision"), taken = `${file}.${process.pid}`;
try {
  renameSync(file, taken);
} catch {
  quiet();
}
var text = readFileSync(taken, "utf8").trim();
rmSync(taken, { force: !0 });
if (!text)
  quiet();
if (agy)
  console.log(JSON.stringify({ injectSteps: [{ systemMessage: { systemMessage: text } }] }));
else
  console.log(JSON.stringify({ hookSpecificOutput: { hookEventName: "PostToolUse", additionalContext: text } }));
