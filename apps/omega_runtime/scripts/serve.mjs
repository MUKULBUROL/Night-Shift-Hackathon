import { spawn } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { resolveOmegaServeToken, validateInternalBridgeToken } from "../lib/auth_config.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const projectDir = resolve(__dirname, "..");
const port = process.env.OMEGA_PORT || "4180";
const host = process.env.OMEGA_HOST || "127.0.0.1";
const runStoreUrl = (process.env.OMEGA_RUN_STORE_URL || "").trim();
if (!runStoreUrl) {
  throw new Error("OMEGA_RUN_STORE_URL environment variable is required.");
}
const tokenFile = resolve(projectDir, process.env.OMEGA_TOKEN_FILE || "serve.token");

const existingFileToken = existsSync(tokenFile) ? readFileSync(tokenFile, "utf8") : null;
const { token, shouldWrite, source } = resolveOmegaServeToken({
  envToken: process.env.OMEGA_BEARER_TOKEN,
  existingFileToken,
  appEnv: process.env.APP_ENV,
  nodeEnv: process.env.NODE_ENV,
});
validateInternalBridgeToken(process.env.CARETAKER_INTERNAL_TOKEN);

if (shouldWrite) {
  writeFileSync(tokenFile, `${token}\n`, { mode: 0o600 });
}
process.stderr.write(`[omega-runtime] auth initialized (source=${source})\n`);

const omegaCli = resolve(projectDir, "node_modules/@future-agi/omega/omega.mjs");
const child = spawn(
  process.execPath,
  [
    omegaCli,
    "serve",
    "--project",
    projectDir,
    "--host",
    host,
    "--port",
    port,
    "--token-file",
    tokenFile,
    "--run-store-url",
    runStoreUrl,
    "--no-studio",
  ],
  {
    stdio: "inherit",
    env: {
      ...process.env,
      OMEGA_FI_TRACING: process.env.OMEGA_FI_TRACING || "off",
    },
  }
);

for (const sig of ["SIGINT", "SIGTERM"]) {
  process.on(sig, () => {
    child.kill(sig);
  });
}

child.on("exit", (code, signal) => {
  if (signal) {
    process.kill(process.pid, signal);
    return;
  }
  process.exit(code ?? 0);
});
