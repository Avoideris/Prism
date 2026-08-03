// __CLI_MANAGER_PI_HOOK__
// Managed by CLI-Manager. Do not edit manually; reinstall from Hook settings.
// Bridges Pi Agent lifecycle events into CLI-Manager tab notifications / live stats.

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const MARKER = "__CLI_MANAGER_PI_HOOK__";
const ENABLED = {
  sessionStart: true,
  running: true,
  stop: true,
};

type NotifyEvent = "SessionStart" | "UserPromptSubmit" | "Stop";

function nonEmpty(value: string | undefined | null): string | null {
  const trimmed = value?.trim();
  return trimmed ? trimmed : null;
}

async function postHookEvent(event: NotifyEvent, sessionId: string | null, message?: string | null) {
  const tabId = nonEmpty(process.env.CLI_MANAGER_TAB_ID);
  const port = nonEmpty(process.env.CLI_MANAGER_NOTIFY_PORT);
  const token = nonEmpty(process.env.CLI_MANAGER_NOTIFY_TOKEN);
  if (!tabId || !port || !token) return;

  const payload = {
    tabId,
    source: "pi",
    event,
    title: titleFor(event),
    message: message ?? null,
    sessionId,
    cwd: process.cwd(),
    timestamp: new Date().toISOString(),
  };

  try {
    await fetch(`http://127.0.0.1:${port}/api/claude-hook`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    });
  } catch {
    // Hook bridge failures must never interrupt Pi.
  }
}

function titleFor(event: NotifyEvent): string {
  switch (event) {
    case "SessionStart":
      return "Pi Agent session started";
    case "UserPromptSubmit":
      return "Pi Agent running";
    case "Stop":
      return "Pi Agent done";
  }
}

function readSessionId(ctx: { sessionManager?: { getSessionId?: () => string | undefined } }): string | null {
  try {
    return nonEmpty(ctx.sessionManager?.getSessionId?.() ?? null);
  } catch {
    return null;
  }
}

export default function (pi: ExtensionAPI) {
  if (ENABLED.sessionStart) {
    pi.on("session_start", async (_event, ctx) => {
      await postHookEvent("SessionStart", readSessionId(ctx));
    });
  }

  if (ENABLED.running) {
    pi.on("agent_start", async (_event, ctx) => {
      await postHookEvent("UserPromptSubmit", readSessionId(ctx));
    });
  }

  if (ENABLED.stop) {
    pi.on("agent_settled", async (_event, ctx) => {
      await postHookEvent("Stop", readSessionId(ctx));
    });
  }

  void MARKER;
}
// CLI_MANAGER_MODULE:sessionStart
// CLI_MANAGER_MODULE:running
// CLI_MANAGER_MODULE:stop
