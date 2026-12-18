import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";

import {
  app as scanApp,
  scanWorkflow,
  prepareAndAnalyzeTool,
  sonarIngestAndTriageTool,
} from "../workflows/scan_workflow.mjs";
import {
  app as remediationApp,
  remediationWorkflow,
  planAndPolicyGateTool,
  tirionRemediateTool,
  deterministicVerifyTool,
  sonarqubeGateTool,
  publishPrTool,
} from "../workflows/remediation_workflow.mjs";
import { buildTirionSubagentProfile } from "../lib/tirion_supervisor.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));

test("omega.studio.json registers scan and remediation workflows", () => {
  const studio = JSON.parse(
    readFileSync(resolve(__dirname, "../omega.studio.json"), "utf8")
  );
  const ids = studio.entries.map((e) => e.id);
  assert.deepEqual(ids, [
    "caretaker-scan-workflow",
    "caretaker-remediation-workflow",
  ]);
  assert.ok(scanWorkflow);
  assert.ok(remediationWorkflow);
});

test("all mutating Omega workflow tools declare annotations.idempotent = true", () => {
  for (const t of [
    prepareAndAnalyzeTool,
    sonarIngestAndTriageTool,
    planAndPolicyGateTool,
    tirionRemediateTool,
    deterministicVerifyTool,
    sonarqubeGateTool,
    publishPrTool,
  ]) {
    assert.equal(t.annotations?.idempotent, true, `Tool ${t.name} must be idempotent`);
  }
});

test("Tirion SubagentSupervisor profile enforces inheritEnv=false and --deny-tool shell", () => {
  const profile = buildTirionSubagentProfile({
    prompt: "Fix null check in Allowed.java",
  });
  assert.equal(profile.inheritEnv, false);
  assert.equal(profile.settingsPath, "/home/sandbox/.tirion/config/user-settings.toml");
  assert.equal(profile.env?.TIRION_HOME, "/home/sandbox/.tirion");
  assert.ok(profile.args.includes("--in-process"));
  assert.ok(profile.args.includes("--ephemeral"));
  assert.ok(profile.args.includes("--deny-tool"));
  assert.ok(profile.args.includes("shell"));
  assert.ok(profile.args.includes("--format"));
  assert.ok(profile.args.includes("result-json"));
});

test("publishPrTool refuses to publish when verification_status !== PASSED or sonar_gate_status === FAILED", async () => {
  const skipped = await publishPrTool.execute({
    remediation_id: "rem-1",
    verification_status: "FAILED",
    sonar_gate_status: "PASSED",
  });
  assert.equal(skipped.verification_status, "FAILED");

  const blockedSonar = await publishPrTool.execute({
    remediation_id: "rem-2",
    verification_status: "PASSED",
    sonar_gate_status: "FAILED",
  });
  assert.equal(blockedSonar.sonar_gate_status, "FAILED");
});

async function withMockBridge(handler, fn) {
  const calls = [];
  const server = createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const bodyText = Buffer.concat(chunks).toString("utf8");
    const body = bodyText ? JSON.parse(bodyText) : {};
    calls.push({
      method: req.method,
      url: req.url,
      token: req.headers["x-caretaker-internal-token"],
      idem: req.headers["x-idempotency-key"],
      body,
    });
    const result = await handler(req.url, body);
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ ok: true, data: result, request_id: "test-req" }));
  });
  await new Promise((resolveListen) => server.listen(0, "127.0.0.1", resolveListen));
  const { port } = server.address();
  const prevUrl = process.env.CARETAKER_API_URL;
  const prevTok = process.env.CARETAKER_INTERNAL_TOKEN;
  process.env.CARETAKER_API_URL = `http://127.0.0.1:${port}`;
  process.env.CARETAKER_INTERNAL_TOKEN = "test-internal-bridge-token-min-32-chars";
  try {
    return await fn(calls);
  } finally {
    if (prevUrl === undefined) delete process.env.CARETAKER_API_URL;
    else process.env.CARETAKER_API_URL = prevUrl;
    if (prevTok === undefined) delete process.env.CARETAKER_INTERNAL_TOKEN;
    else process.env.CARETAKER_INTERNAL_TOKEN = prevTok;
    await new Promise((resolveClose) => server.close(resolveClose));
  }
}

test("scanWorkflow propagates scan_id and summary_counts across every toolStep via .content", async () => {
  await withMockBridge(
    async (url, body) => {
      if (url.endsWith("/execute-analysis")) {
        return {
          scan_id: body.scan_id,
          status: "ANALYZED",
          summary_counts: { total_findings: 3 },
        };
      }
      if (url.endsWith("/sonar-triage")) {
        return {
          scan_id: body.scan_id,
          status: "COMPLETED",
          summary_counts: body.summary_counts,
          sonarqube: { quality_gate: "PASSED" },
        };
      }
      throw new Error(`Unexpected path: ${url}`);
    },
    async (calls) => {
      const result = await scanApp.runWorkflow(scanWorkflow, { scan_id: "scan-uuid-123" });
      assert.equal(calls.length, 2);
      assert.equal(calls[0].body.scan_id, "scan-uuid-123");
      assert.equal(calls[1].body.scan_id, "scan-uuid-123");
      assert.deepEqual(calls[1].body.summary_counts, { total_findings: 3 });
      assert.equal(result.output.workflow, "caretaker-scan-workflow");
      assert.equal(result.output.scan_id, "scan-uuid-123");
      assert.equal(result.output.status, "COMPLETED");
      assert.deepEqual(result.output.summary_counts, { total_findings: 3 });
    }
  );
});

test("remediationWorkflow propagates remediation_id, policy_approved, retries, and PR metadata across every step", async () => {
  await withMockBridge(
    async (url, body) => {
      if (url.endsWith("/plan")) {
        return {
          remediation_id: body.remediation_id,
          policy_approved: true,
          status: "PLANNED",
          max_retries: 2,
          halted: false,
        };
      }
      if (url.endsWith("/tirion-edit")) {
        return {
          remediation_id: "rem-uuid-456",
          attempt: body.attempt,
          policy_approved: true,
          patch_hash: `hash-${body.attempt}`,
          edited_files: ["src/A.java"],
          halted: false,
          max_retries: 2,
        };
      }
      if (url.endsWith("/verify")) {
        const passed = Number(body.attempt) >= 1;
        return {
          remediation_id: "rem-uuid-456",
          attempt: body.attempt,
          policy_approved: true,
          verification_status: passed ? "PASSED" : "FAILED",
          verification_run_id: `vrun-${body.attempt}`,
          can_retry: !passed,
          failure_summary: passed ? null : "SpotBugs residual",
          max_retries: 2,
        };
      }
      if (url.endsWith("/sonar-gate")) {
        return {
          remediation_id: "rem-uuid-456",
          verification_status: "PASSED",
          sonar_gate_status: "PASSED",
          halted: false,
        };
      }
      if (url.endsWith("/publish")) {
        return {
          remediation_id: "rem-uuid-456",
          status: "PR_OPEN",
          pull_request_number: 42,
          url: "https://github.com/acme/repo/pull/42",
        };
      }
      throw new Error(`Unexpected path: ${url}`);
    },
    async (calls) => {
      const result = await remediationApp.runWorkflow(remediationWorkflow, {
        remediation_id: "rem-uuid-456",
      });
      assert.deepEqual(
        calls.map((c) => c.url),
        [
          "/api/v1/internal/remediations/rem-uuid-456/plan",
          "/api/v1/internal/remediations/rem-uuid-456/tirion-edit",
          "/api/v1/internal/remediations/rem-uuid-456/verify",
          "/api/v1/internal/remediations/rem-uuid-456/tirion-edit",
          "/api/v1/internal/remediations/rem-uuid-456/verify",
          "/api/v1/internal/remediations/rem-uuid-456/sonar-gate",
          "/api/v1/internal/remediations/rem-uuid-456/publish",
        ]
      );
      assert.equal(result.output.remediation_id, "rem-uuid-456");
      assert.equal(result.output.status, "PR_OPEN");
      assert.equal(result.output.pull_request_number, 42);
    }
  );
});
