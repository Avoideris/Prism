import fs from "node:fs";

const page = fs.readFileSync("src/app/(main)/ai/chat/page.tsx", "utf8");
const composer = fs.readFileSync("src/components/chat/Composer.tsx", "utf8");
const runs = fs.readFileSync("src/components/ai-chat/useChatRuns.ts", "utf8");

if (!page.includes("useAvailableMcpServers")) throw new Error("chat page does not load MCP servers");
if (!composer.includes("<McpPicker")) throw new Error("Composer does not render MCP picker");
if (!runs.includes("mcp_server_ids: pendingMcpServers")) throw new Error("MCP selection is not sent to backend");
console.log("MCP chat source verification passed");
