"""Per-Authority configuration: remaining values, version history and Incident snapshots.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-13

The baseline ``authority_config`` table holds the values of Requirement 18.1. This revision
adds the values the configuration service (``roadfix_common.config``) also manages, each NULL
meaning "not configured, use the Platform default", with the allowed range as a CHECK:

* ``proximity_distance_m`` 50 to 5,000 m (Requirement 9.9)
* ``signal_source_rate_limit_per_s`` 1 to 10,000 payloads per second (20.14)
* ``review_threshold`` 1 to 99 and ``auto_verify_threshold`` up to 100, above the review
  threshold when both are set (24.6, 24.10, 24.15); ``auto_verification_enabled`` (24.16)
* ``waiting_period_days`` 1 to 60 and ``expiry_period_days`` 1 to 365 (23.3, 24.14)
* ``detection_gap_fraction_pct`` 1% to 100% (27.13)
* ``raw_imagery_retention_days`` 1 to 90 (28.10)
* ``version``: the number of saved changes; each save writes one ``authority_config_version`` row.

``authority_config_version`` keeps every saved configuration with the time it took effect, so
the configuration in force when an Incident or Work_Order was created can be read back even if
it is routed or snapshotted later (Requirement 18.5). ``incident.config_snapshot`` holds the
resolved configuration (Platform defaults applied) copied onto the Incident.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# column, type, CHECK expression, constraint suffix
_RANGED_COLUMNS: tuple[tuple[str, sa.types.TypeEngine, str, str], ...] = (
    ("proximity_distance_m", sa.Integer(), "proximity_distance_m BETWEEN 50 AND 5000", "proximity_distance_range"),
    (
        "signal_source_rate_limit_per_s",
        sa.Integer(),
        "signal_source_rate_limit_per_s BETWEEN 1 AND 10000",
        "signal_source_rate_limit_range",
    ),
    ("review_threshold", sa.Integer(), "review_threshold BETWEEN 1 AND 99", "review_threshold_range"),
    ("auto_verify_threshold", sa.Integer(), "auto_verify_threshold BETWEEN 2 AND 100", "auto_verify_threshold_range"),
    ("waiting_period_days", sa.Integer(), "waiting_period_days BETWEEN 1 AND 60", "waiting_period_range"),
    ("expiry_period_days", sa.Integer(), "expiry_period_days BETWEEN 1 AND 365", "expiry_period_range"),
    (
        "detection_gap_fraction_pct",
        sa.Numeric(5, 2),
        "detection_gap_fraction_pct BETWEEN 1 AND 100",
        "detection_gap_fraction_range",
    ),
    (
        "raw_imagery_retention_days",
        sa.Integer(),
        "raw_imagery_retention_days BETWEEN 1 AND 90",
        "raw_imagery_retention_range",
    ),
)


def upgrade() -> None:
    for column, type_, check, suffix in _RANGED_COLUMNS:
        op.add_column("authority_config", sa.Column(column, type_, nullable=True))
        op.create_check_constraint(op.f(f"ck_authority_config_{suffix}"), "authority_config", check)
    op.add_column("authority_config", sa.Column("auto_verification_enabled", sa.Boolean(), nullable=True))
    op.add_column(
        "authority_config",
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.create_check_constraint(
        op.f("ck_authority_config_thresholds_ordered"),
        "authority_config",
        "auto_verify_threshold IS NULL OR review_threshold IS NULL OR auto_verify_threshold > review_threshold",
    )
    op.create_check_constraint(op.f("ck_authority_config_version_non_negative"), "authority_config", "version >= 0")

    op.create_table(
        "authority_config_version",
        sa.Column(
            "authority_id",
            sa.Text(),
            sa.ForeignKey("authority.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("saved_by", sa.Text(), nullable=False),
        sa.Column(
            "config_values",
            postgresql.JSONB(),
            nullable=False,
            comment="Configured values as saved; absent or null values take the Platform defaults",
        ),
        sa.CheckConstraint("version >= 1", name="version_positive"),
        sa.CheckConstraint("char_length(saved_by) BETWEEN 1 AND 255", name="saved_by_length"),
        sa.CheckConstraint("jsonb_typeof(config_values) = 'object'", name="config_values_object"),
    )
    op.create_index(
        op.f("ix_authority_config_version_authority_id_effective_from"),
        "authority_config_version",
        ["authority_id", "effective_from"],
    )

    op.add_column(
        "incident",
        sa.Column(
            "config_snapshot",
            postgresql.JSONB(),
            nullable=True,
            comment="Authority configuration in force when the Incident was created (Requirement 18.5)",
        ),
    )
    op.create_check_constraint(
        op.f("ck_incident_config_snapshot_object"),
        "incident",
        "config_snapshot IS NULL OR jsonb_typeof(config_snapshot) = 'object'",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_incident_config_snapshot_object"), "incident", type_="check")
    op.drop_column("incident", "config_snapshot")
    op.drop_index(
        op.f("ix_authority_config_version_authority_id_effective_from"), table_name="authority_config_version"
    )
    op.drop_table("authority_config_version")
    op.drop_constraint(op.f("ck_authority_config_version_non_negative"), "authority_config", type_="check")
    op.drop_constraint(op.f("ck_authority_config_thresholds_ordered"), "authority_config", type_="check")
    op.drop_column("authority_config", "version")
    op.drop_column("authority_config", "auto_verification_enabled")
    for column, _type, _check, suffix in reversed(_RANGED_COLUMNS):
        op.drop_constraint(op.f(f"ck_authority_config_{suffix}"), "authority_config", type_="check")
        op.drop_column("authority_config", column)
