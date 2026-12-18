import { validateInternalBridgeToken } from "./auth_config.mjs";
import { appendNightShiftLog } from "./night_shift_logger.mjs";

export function getBridgeConfig() {
  let apiUrl = process.env.CARETAKER_API_URL || "http://127.0.0.1:8000";
  while (apiUrl.endsWith("/")) {
    apiUrl = apiUrl.slice(0, -1);
  }
  const internalToken = validateInternalBridgeToken(process.env.CARETAKER_INTERNAL_TOKEN);
  return { apiUrl, internalToken };
}

export async function callControlPlaneBridge(path, payload, idempotencyKey) {
  const { apiUrl, internalToken } = getBridgeConfig();
  const url = `${apiUrl}${path}`;
  appendNightShiftLog("bridge.request", { path, idempotencyKey });

  const response = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Caretaker-Internal-Token": internalToken,
      ...(idempotencyKey ? { "X-Idempotency-Key": idempotencyKey } : {}),
    },
    body: JSON.stringify(payload ?? {}),
  });

  const text = await response.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { raw: text };
  }

  if (!response.ok) {
    const err = new Error(
      `Control-plane bridge ${path} failed with HTTP ${response.status}: ${JSON.stringify(data)}`
    );
    err.status = response.status;
    err.payload = data;
    throw err;
  }

  appendNightShiftLog("bridge.response", { path, status: response.status });
  return data?.data ?? data;
}
