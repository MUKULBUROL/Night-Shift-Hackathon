import test from "node:test";
import assert from "node:assert/strict";
import { api, sanitizeApiPath } from "../src/api/client.ts";

test("sanitizeApiPath allows normal /api/v1-relative paths and rejects traversal/external URLs", () => {
  assert.equal(sanitizeApiPath("/repositories"), "/repositories");
  assert.equal(sanitizeApiPath("/repositories/123/findings?limit=25"), "/repositories/123/findings?limit=25");
  assert.throws(() => sanitizeApiPath("https://evil.example/api"), /Invalid API path/);
  assert.throws(() => sanitizeApiPath("//evil.example/api"), /Invalid API path/);
  assert.throws(() => sanitizeApiPath("repositories"), /Invalid API path/);
  assert.throws(() => sanitizeApiPath("/repositories/../admin"), /Path traversal/);
});

test("api client sends same-origin /api/v1 requests via validated URL", async () => {
  const prevWindow = globalThis.window;
  const prevFetch = globalThis.fetch;
  let capturedUrl = "";
  try {
    globalThis.window = {
      location: { origin: "http://localhost:5173" },
      sessionStorage: {
        getItem: () => "tok-test",
        setItem: () => {},
        removeItem: () => {},
      },
    };
    globalThis.fetch = async (url) => {
      capturedUrl = String(url);
      return new Response(JSON.stringify({ data: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    };
    const rows = await api.listRepositories();
    assert.deepEqual(rows, []);
    assert.equal(capturedUrl, "http://localhost:5173/api/v1/repositories");
  } finally {
    globalThis.window = prevWindow;
    globalThis.fetch = prevFetch;
  }
});
