import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import {
  OMEGA_SERVE_TOKEN_PATTERN,
  generateOmegaServeToken,
  isValidOmegaServeToken,
  resolveOmegaServeToken,
  validateInternalBridgeToken,
} from "../lib/auth_config.mjs";
import { getBridgeConfig } from "../lib/bridge.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const projectDir = resolve(__dirname, "..");

test("generateOmegaServeToken produces 32 random bytes base64url (43 chars)", () => {
  const token = generateOmegaServeToken();
  assert.equal(token.length, 43);
  assert.match(token, OMEGA_SERVE_TOKEN_PATTERN);
  assert.equal(isValidOmegaServeToken(token), true);
  assert.notEqual(generateOmegaServeToken(), token);
});

test("isValidOmegaServeToken rejects legacy 48-char hex and placeholder tokens", () => {
  assert.equal(isValidOmegaServeToken("a".repeat(48)), false);
  assert.equal(isValidOmegaServeToken("caretaker-omega-dev-token"), false);
  assert.equal(isValidOmegaServeToken("replace-with-omega-serve-token"), false);
  assert.equal(isValidOmegaServeToken(""), false);
});

test("resolveOmegaServeToken enforces environment policy and syncs serve.token without printing secrets", () => {
  const devResult = resolveOmegaServeToken({ appEnv: "local", envToken: "", existingFileToken: null });
  assert.equal(devResult.shouldWrite, true);
  assert.equal(devResult.source, "generated");
  assert.equal(isValidOmegaServeToken(devResult.token), true);

  assert.throws(
    () =>
      resolveOmegaServeToken({
        appEnv: "prod",
        envToken: "",
        existingFileToken: null,
      }),
    /required in staging\/production/
  );

  const validEnv = generateOmegaServeToken();
  const synced = resolveOmegaServeToken({
    appEnv: "prod",
    envToken: validEnv,
    existingFileToken: generateOmegaServeToken(),
  });
  assert.equal(synced.token, validEnv);
  assert.equal(synced.shouldWrite, true);

  const secretCandidate = "invalid-secret-should-not-echo-in-error-message";
  let thrownMsg = "";
  try {
    resolveOmegaServeToken({ appEnv: "local", envToken: secretCandidate });
  } catch (err) {
    thrownMsg = err.message;
  }
  assert.match(thrownMsg, /Invalid OMEGA_BEARER_TOKEN/);
  assert.equal(thrownMsg.includes(secretCandidate), false);
});

test("getBridgeConfig and validateInternalBridgeToken reject missing or placeholder internal tokens", () => {
  const prev = process.env.CARETAKER_INTERNAL_TOKEN;
  try {
    delete process.env.CARETAKER_INTERNAL_TOKEN;
    assert.throws(() => getBridgeConfig(), /CARETAKER_INTERNAL_TOKEN/);

    process.env.CARETAKER_INTERNAL_TOKEN = "replace-with-internal-bridge-token-min-32-chars";
    assert.throws(() => getBridgeConfig(), /CARETAKER_INTERNAL_TOKEN/);

    process.env.CARETAKER_INTERNAL_TOKEN = "short-token";
    assert.throws(() => validateInternalBridgeToken(), /CARETAKER_INTERNAL_TOKEN/);

    const goodToken = "valid-test-internal-bridge-token-at-least-32ch";
    process.env.CARETAKER_INTERNAL_TOKEN = goodToken;
    process.env.CARETAKER_API_URL = "http://127.0.0.1:8000///";
    assert.equal(getBridgeConfig().internalToken, goodToken);
    assert.equal(getBridgeConfig().apiUrl, "http://127.0.0.1:8000");
  } finally {
    delete process.env.CARETAKER_API_URL;
    if (prev === undefined) delete process.env.CARETAKER_INTERNAL_TOKEN;
    else process.env.CARETAKER_INTERNAL_TOKEN = prev;
  }
});

test("serve.mjs fails closed when OMEGA_RUN_STORE_URL is missing", () => {
  const res = spawnSync(process.execPath, [resolve(projectDir, "scripts/serve.mjs")], {
    cwd: projectDir,
    encoding: "utf8",
    env: {
      ...process.env,
      OMEGA_RUN_STORE_URL: "",
    },
  });
  assert.notEqual(res.status, 0);
  assert.match(`${res.stderr || ""}`, /OMEGA_RUN_STORE_URL/);
});

test("serve.mjs fails closed on invalid OMEGA_BEARER_TOKEN and never prints token values", () => {
  const tmpDir = mkdtempSync(join(tmpdir(), "omega-auth-test-"));
  const tokenPath = join(tmpDir, "serve.token");
  const badToken = "caretaker-omega-dev-token";
  try {
    writeFileSync(tokenPath, "stale-invalid-token\n");
    const res = spawnSync(process.execPath, [resolve(projectDir, "scripts/serve.mjs")], {
      cwd: projectDir,
      encoding: "utf8",
      env: {
        ...process.env,
        APP_ENV: "local",
        OMEGA_RUN_STORE_URL: "postgresql://localhost:5432/caretaker?sslmode=disable",
        OMEGA_TOKEN_FILE: tokenPath,
        OMEGA_BEARER_TOKEN: badToken,
        CARETAKER_INTERNAL_TOKEN: "valid-test-internal-bridge-token-at-least-32ch",
      },
    });
    assert.notEqual(res.status, 0);
    const combinedOutput = `${res.stdout || ""}\n${res.stderr || ""}`;
    assert.equal(combinedOutput.includes(badToken), false);
    assert.equal(readFileSync(tokenPath, "utf8"), "stale-invalid-token\n");
  } finally {
    rmSync(tmpDir, { recursive: true, force: true });
  }
});
