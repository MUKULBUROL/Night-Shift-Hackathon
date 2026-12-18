import { appendFileSync, mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";

const SECRET_RE =
  /(gh[pousr]_[A-Za-z0-9_]{8,}|AIza[0-9A-Za-z_-]{16,}|sk-[A-Za-z0-9]{12,}|Bearer\s+[A-Za-z0-9._-]{12,})/gi;

export function redactSecrets(text) {
  return String(text ?? "").replace(SECRET_RE, "[REDACTED]");
}

export function appendNightShiftLog(eventName, detail = {}) {
  const logPath = resolve(
    process.env.NIGHT_SHIFT_LOG_PATH || "../../runs/night-shift.log"
  );
  mkdirSync(dirname(logPath), { recursive: true });
  const ts = new Date().toISOString();
  const safeDetail = redactSecrets(JSON.stringify(detail));
  const line = `[${ts}] [omega] ${eventName} ${safeDetail}\n`;
  appendFileSync(logPath, line, "utf8");
  return line;
}
