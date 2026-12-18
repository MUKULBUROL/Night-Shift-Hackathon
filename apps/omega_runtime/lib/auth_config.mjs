import { randomBytes } from "node:crypto";

export const OMEGA_SERVE_TOKEN_PATTERN = /^[A-Za-z0-9_-]{43}$/;

const PLACEHOLDER_TOKENS = new Set([
  "replace-with-omega-serve-token",
  "caretaker-omega-dev-token",
  "replace-with-internal-bridge-token-min-32-chars",
]);

export function isPlaceholderSecret(value) {
  if (typeof value !== "string") return true;
  const normalized = value.trim().toLowerCase();
  if (!normalized) return true;
  if (PLACEHOLDER_TOKENS.has(normalized)) return true;
  return (
    normalized.includes("replace-with-") ||
    normalized.includes("changeme") ||
    normalized.includes("placeholder")
  );
}

export function generateOmegaServeToken() {
  return randomBytes(32).toString("base64url");
}

export function isValidOmegaServeToken(token) {
  if (typeof token !== "string") return false;
  const trimmed = token.trim();
  return !isPlaceholderSecret(trimmed) && OMEGA_SERVE_TOKEN_PATTERN.test(trimmed);
}

export function isDeployedEnvironment({ appEnv = process.env.APP_ENV, nodeEnv = process.env.NODE_ENV } = {}) {
  const env = (appEnv || nodeEnv || "local").trim().toLowerCase();
  return env === "prod" || env === "production" || env === "staging";
}

export function resolveOmegaServeToken({
  envToken = process.env.OMEGA_BEARER_TOKEN,
  existingFileToken = null,
  appEnv = process.env.APP_ENV,
  nodeEnv = process.env.NODE_ENV,
} = {}) {
  const trimmedEnv = (envToken || "").trim();
  if (trimmedEnv) {
    if (!isValidOmegaServeToken(trimmedEnv)) {
      throw new Error(
        "Invalid OMEGA_BEARER_TOKEN: expected 32 random bytes encoded as 43-char base64url."
      );
    }
    const existingTrimmed = (existingFileToken || "").trim();
    return {
      token: trimmedEnv,
      shouldWrite: existingTrimmed !== trimmedEnv,
      source: "env",
    };
  }

  if (existingFileToken !== null && existingFileToken !== undefined) {
    const existingTrimmed = String(existingFileToken).trim();
    if (!isValidOmegaServeToken(existingTrimmed)) {
      throw new Error(
        "Existing Omega token file does not contain a valid 43-char base64url token; remove or replace it."
      );
    }
    return { token: existingTrimmed, shouldWrite: false, source: "file" };
  }

  if (isDeployedEnvironment({ appEnv, nodeEnv })) {
    throw new Error(
      "OMEGA_BEARER_TOKEN or an existing valid OMEGA_TOKEN_FILE is required in staging/production."
    );
  }

  return {
    token: generateOmegaServeToken(),
    shouldWrite: true,
    source: "generated",
  };
}

export function validateInternalBridgeToken(
  token = process.env.CARETAKER_INTERNAL_TOKEN
) {
  const trimmed = typeof token === "string" ? token.trim() : "";
  if (isPlaceholderSecret(trimmed) || trimmed.length < 32) {
    throw new Error(
      "CARETAKER_INTERNAL_TOKEN must be configured with a non-placeholder secret (>= 32 chars)."
    );
  }
  return trimmed;
}
