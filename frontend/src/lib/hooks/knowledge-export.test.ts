import { beforeEach, describe, expect, it, vi } from "vitest";

const apiMock = vi.hoisted(() => ({}));
vi.mock("../api", () => ({ default: apiMock, getAccessToken: () => "test-token" }));
vi.mock("swr", () => ({ mutate: vi.fn() }));
vi.mock("../swr", () => ({ useApi: vi.fn(), usePagedApi: vi.fn(), invalidatePaged: vi.fn() }));

import { exportKBDocumentDocx, exportKBDocumentXlsx } from "./knowledge";

describe("knowledge document exports", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true,
      blob: async () => new Blob(["file"]),
      headers: { get: () => null },
    }));
    vi.stubGlobal("URL", { createObjectURL: vi.fn(() => "blob:test"), revokeObjectURL: vi.fn() });
    vi.stubGlobal("document", {
      createElement: () => ({ click: vi.fn(), remove: vi.fn(), href: "", download: "" }),
      body: { appendChild: vi.fn() },
    });
  });

  it.each([
    [exportKBDocumentDocx, "docx"],
    [exportKBDocumentXlsx, "xlsx"],
  ])("sends Bearer auth for %s export", async (run, format) => {
    await run(7, "report");
    expect(fetch).toHaveBeenCalledWith(
      `/api/v1/knowledge/documents/7/export?format=${format}`,
      { credentials: "include", headers: { Authorization: "Bearer test-token" } },
    );
  });
});
