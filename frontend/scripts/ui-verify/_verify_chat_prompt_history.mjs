import fs from "node:fs";

const hook = fs.readFileSync("src/components/chat/usePromptHistory.ts", "utf8");
const composer = fs.readFileSync("src/components/chat/Composer.tsx", "utf8");

for (const required of ["ArrowUp", "ArrowDown", "isComposing", "event.shiftKey", "requestAnimationFrame"]) {
  if (!hook.includes(required)) throw new Error(`prompt history missing: ${required}`);
}
if (!composer.includes("onHistoryKeyDown(e)")) throw new Error("Composer did not wire prompt history");
console.log("prompt history source verification passed");
