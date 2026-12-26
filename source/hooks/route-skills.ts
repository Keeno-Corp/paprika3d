// UserPromptSubmit / PreInvocation hook entrypoint: runs unconditionally when invoked directly or via hooks/start.js.
// Uses node: APIs only (never Bun.* or import.meta.dir).
import { json } from "node:stream/consumers";
import { formatReminder, matchSkills } from "./route-skills-lib.ts";

const input: any = await json(process.stdin).catch(() => null);
const agy = !!input && (input.hookEventName === "PreInvocation" || ("conversationId" in input && !("session_id" in input)));
// Antigravity fires PreInvocation before every model call in a turn; only route on the first call (invocationNum 0).
if (agy && input.hookEventName === "PreInvocation" && Number(input.invocationNum ?? 0) !== 0) {
  console.log("{}");
  process.exit(0);
}
const prompt = String(input?.prompt ?? input?.user_prompt ?? input?.lastUserInput ?? input?.message ?? "");
const cwd = typeof input?.cwd === "string" ? input.cwd : input?.workspacePaths?.[0];
const msg = formatReminder(matchSkills(prompt, cwd));

if (!msg) {
  if (agy) console.log("{}");
  process.exit(0);
}

if (agy) {
  console.log(JSON.stringify({ injectSteps: [{ systemMessage: { systemMessage: msg } }] }));
} else {
  console.log(JSON.stringify({
    hookSpecificOutput: {
      hookEventName: "UserPromptSubmit",
      additionalContext: msg,
    },
  }));
}
process.exit(0);
