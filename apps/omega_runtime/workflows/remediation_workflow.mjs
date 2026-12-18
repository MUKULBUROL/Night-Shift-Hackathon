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
import { createSupervisedTirionRunner } from "../lib/tirion_supervisor.mjs";

const supervisedTirion = createSupervisedTirionRunner(({ remediationId, attempt, payload }) =>
  callControlPlaneBridge(
    `/api/v1/internal/remediations/${encodeURIComponent(remediationId)}/tirion-edit`,
    payload,
    `remediation:${remediationId}:edit:${attempt}`
  )
);

export const planAndPolicyGateTool = tool({
  name: "caretaker_plan_and_policy_gate",
  description:
    "Generate RemediationPlan via Planner LLMGateway and evaluate deterministically via PolicyEvaluator.",
  inputSchema: jsonObjectSchema({}, { additionalProperties: true }),
  annotations: { idempotent: true, readOnly: false },
  async execute(input) {
    const remediationId = input?.remediation_id;
    if (!remediationId) {
      throw new Error("remediation_id is required");
    }
    appendNightShiftLog("remediation.superstep.plan_and_policy_gate", { remediationId });
    return await callControlPlaneBridge(
      `/api/v1/internal/remediations/${encodeURIComponent(remediationId)}/plan`,
      input,
      `remediation:${remediationId}:plan`
    );
  },
});

export const tirionRemediateTool = tool({
  name: "caretaker_tirion_remediate",
  description:
    "Execute bounded Tirion solver inside isolated Control-Plane Tirion sandbox (attempt 0).",
  inputSchema: jsonObjectSchema({}, { additionalProperties: true }),
  annotations: { idempotent: true, readOnly: false },
  async execute(input) {
    if (input?.halted || !input?.policy_approved) {
      return { ...input, halted: true, skip_reason: input?.status || "NEEDS_REVIEW" };
    }
    const remediationId = input.remediation_id;
    const attempt = Number(input.attempt ?? 0);
    appendNightShiftLog("remediation.superstep.tirion_remediate", { remediationId, attempt });
    return await supervisedTirion.executeEdit({
      remediationId,
      attempt,
      payload: { ...input, attempt },
    });
  },
});

export const deterministicVerifyTool = tool({
  name: "caretaker_deterministic_verify",
  description:
    "Run offline VerificationRunner (DIFF_POLICY..BUILD) and bounded RECOVERING retries (<= 2).",
  inputSchema: jsonObjectSchema({}, { additionalProperties: true }),
  annotations: { idempotent: true, readOnly: false },
  async execute(input) {
    if (input?.halted || !input?.policy_approved) {
      return { ...input, halted: true };
    }
    const remediationId = input.remediation_id;
    const maxRetries = Math.min(Number(input?.max_retries ?? 2), 2);
    let current = input;
    let attempt = Number(current?.attempt ?? 0);

    while (attempt <= maxRetries) {
      appendNightShiftLog("remediation.superstep.deterministic_verify", {
        remediationId,
        attempt,
      });
      const verified = await callControlPlaneBridge(
        `/api/v1/internal/remediations/${encodeURIComponent(remediationId)}/verify`,
        { ...current, attempt },
        `remediation:${remediationId}:verify:${attempt}`
      );
      if (verified?.verification_status === "PASSED") {
        return { ...verified, attempt };
      }
      if (!verified?.can_retry || attempt >= maxRetries) {
        return { ...verified, attempt, halted: true };
      }
      attempt += 1;
      appendNightShiftLog("remediation.superstep.recovering", { remediationId, attempt });
      current = await supervisedTirion.executeEdit({
        remediationId,
        attempt,
        payload: {
          ...verified,
          attempt,
          failure_feedback: verified?.failure_summary || "Previous verification failed",
        },
      });
    }
    return { ...current, halted: true };
  },
});

export const sonarqubeGateTool = tool({
  name: "caretaker_sonarqube_gate",
  description:
    "Verify authoritative unweakened SonarQube Quality Gate (PASSED or honest UNAVAILABLE).",
  inputSchema: jsonObjectSchema({}, { additionalProperties: true }),
  annotations: { idempotent: true, readOnly: false },
  async execute(input) {
    if (input?.halted || input?.verification_status !== "PASSED") {
      return { ...input, halted: true };
    }
    const remediationId = input.remediation_id;
    appendNightShiftLog("remediation.superstep.sonarqube_gate", { remediationId });
    return await callControlPlaneBridge(
      `/api/v1/internal/remediations/${encodeURIComponent(remediationId)}/sonar-gate`,
      input,
      `remediation:${remediationId}:sonar`
    );
  },
});

export const publishPrTool = tool({
  name: "caretaker_publish_pr",
  description:
    "Publish verified remediation via Control-Plane PRPublisher onto caretaker/* branch (never default branch).",
  inputSchema: jsonObjectSchema({}, { additionalProperties: true }),
  annotations: { idempotent: true, readOnly: false },
  async execute(input) {
    if (
      input?.halted ||
      input?.verification_status !== "PASSED" ||
      input?.sonar_gate_status === "FAILED"
    ) {
      appendNightShiftLog("remediation.publish_skipped", {
        remediation_id: input?.remediation_id,
        status: input?.status,
        verification_status: input?.verification_status,
        sonar_gate_status: input?.sonar_gate_status,
      });
      return input;
    }
    const remediationId = input.remediation_id;
    appendNightShiftLog("remediation.superstep.publish_pr", { remediationId });
    return await callControlPlaneBridge(
      `/api/v1/internal/remediations/${encodeURIComponent(remediationId)}/publish`,
      input,
      `remediation:${remediationId}:publish`
    );
  },
});

export const app = createOmega({
  tools: [
    planAndPolicyGateTool,
    tirionRemediateTool,
    deterministicVerifyTool,
    sonarqubeGateTool,
    publishPrTool,
  ],
});

export const remediationWorkflow = defineWorkflow({
  id: "caretaker-remediation-workflow",
  name: "Codebase Caretaker Supervised Remediation Workflow",
  steps: [
    inputStep("input"),
    toolStep("plan_and_policy_gate", planAndPolicyGateTool, { input: "{{input}}" }),
    toolStep("tirion_remediate", tirionRemediateTool, {
      inputFrom: "nodes.plan_and_policy_gate.content",
    }),
    toolStep("deterministic_verify", deterministicVerifyTool, {
      inputFrom: "nodes.tirion_remediate.content",
    }),
    toolStep("sonarqube_gate", sonarqubeGateTool, {
      inputFrom: "nodes.deterministic_verify.content",
    }),
    toolStep("publish_pr", publishPrTool, {
      inputFrom: "nodes.sonarqube_gate.content",
    }),
    outputStep("final", { inputFrom: "nodes.publish_pr.content" }),
  ],
});
