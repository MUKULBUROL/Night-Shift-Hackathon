interface StatusBadgeProps {
  status: string;
}

export function StatusBadge({ status }: StatusBadgeProps) {
  const normalized = status.toUpperCase();

  if (["COMPLETED", "PASSED", "OK", "FIXED", "MERGED", "ELIGIBLE", "ACTIVE"].includes(normalized)) {
    return (
      <span className="badge badge-ok" aria-label={`Status: ${normalized}`}>
        <span aria-hidden="true">✓</span> {normalized}
      </span>
    );
  }

  if (["FAILED", "CRITICAL", "HIGH", "POLICY_BLOCKED", "ERROR"].includes(normalized)) {
    return (
      <span className="badge badge-err" aria-label={`Status: ${normalized}`}>
        <span aria-hidden="true">✕</span> {normalized}
      </span>
    );
  }

  if (
    [
      "NEEDS_REVIEW",
      "PARTIAL",
      "RECOVERING",
      "MEDIUM",
      "SKIPPED_BUDGET",
      "UNAVAILABLE",
      "INCOMPLETE",
    ].includes(normalized)
  ) {
    return (
      <span className="badge badge-warn" aria-label={`Status: ${normalized}`}>
        <span aria-hidden="true">⚠</span> {normalized}
      </span>
    );
  }

  if (
    [
      "QUEUED",
      "PREPARING",
      "CHECKING_OUT",
      "ANALYZING",
      "PRIORITIZING",
      "PLANNING",
      "EDITING",
      "VERIFYING",
      "PUBLISHING",
      "RUNNING",
      "OPEN",
    ].includes(normalized)
  ) {
    return (
      <span className="badge badge-info" aria-label={`Status: ${normalized}`}>
        <span aria-hidden="true">●</span> {normalized}
      </span>
    );
  }

  return (
    <span className="badge badge-neutral" aria-label={`Status: ${normalized}`}>
      <span aria-hidden="true">–</span> {normalized}
    </span>
  );
}
