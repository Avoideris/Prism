import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ post: vi.fn(), get: vi.fn() }));

vi.mock("./api", () => ({ default: mocks }));

import { useAuth } from "./auth";

function memoryStorage() {
  const values = new Map<string, string>();
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
    clear: () => values.clear(),
  };
}

describe("auth login persistence", () => {
  let storage: ReturnType<typeof memoryStorage>;

  beforeEach(() => {
    storage = memoryStorage();
    vi.stubGlobal("localStorage", storage);
    useAuth.setState({ token: null, user: null, ready: false });
    mocks.post.mockReset();
    mocks.get.mockReset();
    mocks.post.mockResolvedValue({ access_token: "issued-token" });
  });

  it("does not persist a token when loading the user fails", async () => {
    mocks.get.mockRejectedValue(new Error("temporary backend failure"));

    await expect(useAuth.getState().login("alice", "secret")).rejects.toThrow(
      "temporary backend failure",
    );

    expect(mocks.get).toHaveBeenCalledWith("/auth/me", {
      headers: { Authorization: "Bearer issued-token" },
    });
    expect(storage.getItem("atp_token")).toBeNull();
    expect(storage.getItem("atp_user")).toBeNull();
    expect(useAuth.getState()).toMatchObject({ token: null, user: null });
  });

  it("persists the token and user after profile loading succeeds", async () => {
    mocks.get.mockResolvedValue({
      id: 7,
      username: "alice",
      email: "alice@example.test",
      roles: [{ id: 1, code: "reader", permissions: "case:read" }],
    });

    await useAuth.getState().login("alice", "secret");

    expect(storage.getItem("atp_token")).toBe("issued-token");
    expect(JSON.parse(storage.getItem("atp_user")!)).toMatchObject({
      id: 7,
      permissions: ["case:read"],
    });
    expect(useAuth.getState()).toMatchObject({ token: "issued-token", ready: true });
  });
});
