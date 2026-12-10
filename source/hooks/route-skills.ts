// UserPromptSubmit hook entrypoint: runs unconditionally when invoked directly or via hooks/start.js.
// Uses node: APIs only (never Bun.* or import.meta.dir).
import { json } from "node:stream/consumers";
import { formatReminder, matchSkills } from "./route-skills-lib.ts";

const input: any = await json(process.stdin).catch(() => null);
const agy = !!input && ("conversationId" in input && !("session_id" in input));
const prompt = String(input?.prompt ?? input?.user_prompt ?? input?.message ?? "");
const cwd = typeof input?.cwd === "string" ? input.cwd : input?.workspacePaths?.[0];
const msg = formatReminder(matchSkills(prompt, cwd));

if (!msg) {
  if (agy) console.log("{}");
  process.exit(0);
}

if (agy) {
  console.log(JSON.stringify({ systemMessage: msg }));
} else {
  console.log(JSON.stringify({
    hookSpecificOutput: {
      hookEventName: "UserPromptSubmit",
      additionalContext: msg,
    },
  }));
}
process.exit(0);
