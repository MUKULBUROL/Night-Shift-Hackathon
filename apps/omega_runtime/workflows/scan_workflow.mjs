import {
  createOmega,
  defineWorkflow,
  inputStep,
  jsonObjectSchema,
  outputStep,
  tool,
  toolStep,
} from "@future-agi/omega-core";
import { callControlPlaneBridge } from "../lib/bridge.mjs";
import { appendNightShiftLog } from "../lib/night_shift_logger.mjs";

export const prepareAndAnalyzeTool = tool({
  name: "caretaker_prepare_and_analyze",
  description:
    "Run pinned-SHA sandbox analysis and persist normalized findings idempotently.",
  inputSchema: jsonObjectSchema({}, { additionalProperties: true }),
  annotations: { idempotent: true, readOnly: false },
  async execute(input) {
    const scanId = input?.scan_id;
    if (!scanId) {
      throw new Error("scan_id is required for prepare_and_analyze");
    }
    const idemKey = `scan:${scanId}:analyze`;
    appendNightShiftLog("scan.superstep.prepare_and_analyze", { scanId });
    return await callControlPlaneBridge(
      `/api/v1/internal/scans/${encodeURIComponent(scanId)}/execute-analysis`,
      input,
      idemKey
    );
  },
});

export const sonarIngestAndTriageTool = tool({
  name: "caretaker_sonar_ingest_and_triage",
  description:
    "Ingest SonarQube Cloud issues (if configured), apply prioritization, and finalize scan summary.",
  inputSchema: jsonObjectSchema({}, { additionalProperties: true }),
  annotations: { idempotent: true, readOnly: false },
  async execute(input) {
    const scanId = input?.scan_id;
    if (!scanId) {
      throw new Error("scan_id is required for sonar_ingest_and_triage");
    }
    const idemKey = `scan:${scanId}:sonar_triage`;
    appendNightShiftLog("scan.superstep.sonar_triage", { scanId });
    return await callControlPlaneBridge(
      `/api/v1/internal/scans/${encodeURIComponent(scanId)}/sonar-triage`,
      input,
      idemKey
    );
  },
});

export const completeScanTool = tool({
  name: "caretaker_complete_scan",
  description: "Record Night Shift completion marker for scan workflow.",
  inputSchema: jsonObjectSchema({}, { additionalProperties: true }),
  annotations: { idempotent: true, readOnly: true },
  async execute(input) {
    appendNightShiftLog("scan.completed", {
      scan_id: input?.scan_id,
      status: input?.status ?? "COMPLETED",
    });
    return {
      workflow: "caretaker-scan-workflow",
      status: input?.status ?? "COMPLETED",
      scan_id: input?.scan_id ?? null,
      summary_counts: input?.summary_counts ?? {},
      sonarqube: input?.sonarqube ?? {},
    };
  },
});

export const app = createOmega({
  tools: [prepareAndAnalyzeTool, sonarIngestAndTriageTool, completeScanTool],
});

export const scanWorkflow = defineWorkflow({
  id: "caretaker-scan-workflow",
  name: "Codebase Caretaker Scan & Triage Workflow",
  steps: [
    inputStep("input"),
    toolStep("prepare_and_analyze", prepareAndAnalyzeTool, { input: "{{input}}" }),
    toolStep("sonar_ingest_and_triage", sonarIngestAndTriageTool, {
      inputFrom: "nodes.prepare_and_analyze.content",
    }),
    toolStep("complete_scan", completeScanTool, {
      inputFrom: "nodes.sonar_ingest_and_triage.content",
    }),
    outputStep("final", { inputFrom: "nodes.complete_scan.content" }),
  ],
});
