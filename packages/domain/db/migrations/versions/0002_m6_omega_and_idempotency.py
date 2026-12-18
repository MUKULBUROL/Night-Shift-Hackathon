"""M6 Omega correlation, SonarQube repo config, and crash-resume idempotency constraints.

Revision ID: 0002_m6_omega_and_idempotency
Revises: 0001_initial_schema
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_m6_omega_and_idempotency"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("repository_settings", sa.Column("sonar_project_key", sa.Text(), nullable=True))

    op.add_column("agent_runs", sa.Column("omega_thread_id", sa.Text(), nullable=True))
    op.add_column("agent_runs", sa.Column("omega_run_id", sa.Text(), nullable=True))
    op.create_index("idx_agent_runs_omega_run_id", "agent_runs", ["omega_run_id"])

    op.create_unique_constraint(
        "uq_finding_occurrences_finding_scan",
        "finding_occurrences",
        ["finding_id", "scan_run_id"],
    )

    op.add_column("usage_records", sa.Column("idempotency_key", sa.Text(), nullable=True))
    op.create_unique_constraint(
        "uq_usage_records_idempotency_key", "usage_records", ["idempotency_key"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_usage_records_idempotency_key", "usage_records", type_="unique")
    op.drop_column("usage_records", "idempotency_key")

    op.drop_constraint(
        "uq_finding_occurrences_finding_scan", "finding_occurrences", type_="unique"
    )

    op.drop_index("idx_agent_runs_omega_run_id", table_name="agent_runs")
    op.drop_column("agent_runs", "omega_run_id")
    op.drop_column("agent_runs", "omega_thread_id")

    op.drop_column("repository_settings", "sonar_project_key")
