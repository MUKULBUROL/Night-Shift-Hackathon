import {
  CommandSubagentRunner,
  InMemorySubagentSessionStore,
  SubagentSupervisor,
} from "@future-agi/omega-core";

/**
 * Build the locked ADR-011 / OD-14 Tirion SubagentSupervisor profile.
 * Never runs on bare host LocalSandbox; always sets inheritEnv: false and --deny-tool shell.
 */
export function buildTirionSubagentProfile({
  prompt,
  outputSchemaPath = "/tmp/caretaker_tirion_schema.json",
  timeoutMs = 180_000,
}) {
  return {
    id: "tirion-bounded-coder",
    name: "Tirion Bounded Coding Worker",
    runtime: "tirion-cli",
    command: "/usr/local/bin/tirion",
    args: [
      "--in-process",
      "--ephemeral",
      "--shell-sandbox",
      "external",
      "--access-profile",
      "caretaker",
      "--prompt-permission-mode",
      "fail-on-ask",
      "--deny-tool",
      "shell",
      "--format",
      "result-json",
      "--output-schema",
      `@${outputSchemaPath}`,
      "--prompt",
      prompt,
    ],
    cwd: "/workspace",
    inheritEnv: false,
    timeoutMs,
    settingsPath: "/home/sandbox/.tirion/config/user-settings.toml",
    env: {
      HOME: "/home/sandbox",
      TIRION_HOME: "/home/sandbox/.tirion",
      TIRION_TELEMETRY_ENABLED: "false",
      TIRION_TRACE_UPLOADS_ENABLED: "false",
    },
  };
}

/**
 * Create a Control-Plane-backed Omega SubagentSupervisor (zero Docker socket in Omega).
 * The provided sandbox executor delegates via the authenticated Control-Plane HTTP bridge.
 */
export function createSupervisedTirionRunner(bridgeExecutor) {
  const store = new InMemorySubagentSessionStore();
  const runner = new CommandSubagentRunner({ defaultTimeoutMs: 180_000 });
  const supervisor = new SubagentSupervisor({
    supervisorId: "caretaker_tirion_supervisor",
    runner,
    store,
    maxDepth: 2,
    maxConcurrent: 1,
  });
  return {
    supervisor,
    sandbox: {
      mode: "control-plane-bridge",
      run: bridgeExecutor,
    },
    async executeEdit({ remediationId, attempt, payload }) {
      const profile = buildTirionSubagentProfile({
        prompt: `Remediate ${remediationId} attempt ${attempt}`,
      });
      return await bridgeExecutor({
        remediationId,
        attempt,
        profile,
        payload,
      });
    },
  };
}
