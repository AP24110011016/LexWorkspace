import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("api authentication handling", () => {
  it("does not mark an unauthenticated request as an expired session", async () => {
    const location = { href: "" };
    vi.stubGlobal("window", {
      location,
      sessionStorage: { getItem: () => null, removeItem: vi.fn() },
    });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: "Not authenticated" }), {
        status: 401,
        headers: { "content-type": "application/json" },
      }),
    ));

    await expect(api("/api/matters")).rejects.toBeInstanceOf(ApiError);
    expect(location.href).toBe("");
  });
});
