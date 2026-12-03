import { beforeEach, describe, expect, it, vi } from "vitest";
import api from "./api";
import { fetchAuthenticatedScreenshot, screenshotRequestPath } from "./authenticatedScreenshot";

vi.mock("./api", () => ({ default: { get: vi.fn() } }));
const mockedGet = vi.mocked(api.get);

beforeEach(() => { mockedGet.mockReset(); });

describe("authenticated screenshot loading", () => {
  it("maps current and legacy screenshot URLs to the protected API", () => {
    expect(screenshotRequestPath("/uploads/ui-screenshots/case-1.png")).toBe(
      "/execution/screenshots/case-1.png",
    );
    expect(screenshotRequestPath("/execution/screenshots/case-2.png")).toBe(
      "/execution/screenshots/case-2.png",
    );
  });

  it("rejects external and malformed paths before requesting", () => {
    expect(() => screenshotRequestPath("https://outside.test/uploads/ui-screenshots/a.png")).toThrow();
    expect(() => screenshotRequestPath("/uploads/ui-screenshots/../secret.png")).toThrow();
    expect(mockedGet).not.toHaveBeenCalled();
  });

  it("loads the image as a blob through the authenticated API client", async () => {
    const image = new Blob(["png"], { type: "image/png" });
    mockedGet.mockResolvedValueOnce(image as never);
    await expect(fetchAuthenticatedScreenshot("/uploads/ui-screenshots/a.png")).resolves.toBe(image);
    expect(mockedGet).toHaveBeenCalledWith("/execution/screenshots/a.png", { responseType: "blob" });
  });
});
