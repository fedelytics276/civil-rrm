"""Reporting_Service: Report channel details, in-app photos and the durable intake queue.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-13

Requirements 4.1, 4.5, 4.7, 4.10, 4.11, 19.3, 19.4 and 19.5. The baseline ``report`` table already
holds the reference number, channel, location, description and registered ``reporter_user_id``.
This revision adds:

* ``report.location_source``: device GPS (mobile app, lite web app), shared through the channel
  (USSD, WhatsApp) or captured by the operator (call centre). App channels always use device GPS.
* ``report.reporter_subject``: OIDC subject of a registered reporter, so a Report is linked to
  the account even when the reporter has no ``app_user`` row (Requirement 4.7).
* ``report.idempotency_key``: the device's local Report id, or the channel's session or message
  id, unique per channel. A retried upload returns the Report already created instead of a
  second one.
* ``report.channel_contact`` and ``report.captured_by``: the USSD/WhatsApp/call-centre number
  replies go to, and the call-centre agent who captured the Report.
* ``report_photo``: up to 5 in-app photos per Report with the embedded GPS and capture time;
  the image bytes live in object storage under ``storage_key``.
* ``report_intake`` and ``report_intake_day``: the durable intake queue. A Report and its queue
  row commit in one transaction before receipt is confirmed. Each row carries its position in
  the SAST calendar day and the hand-off deadline of that tier; the consumer passes Reports to
  the Dedup_Service earliest deadline first and records the hand-off.

Existing Reports get an intake row: linked ones are marked handed off at receipt, unlinked ones
are due at once.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import sqlalchemy as sa
from alembic import op

from roadfix_common.db import wgs84_geometry
from roadfix_common.domain.enums import APP_REPORT_CHANNELS, ReportChannel, ReportLocationSource

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(column: str, values: Iterable[str]) -> str:
    return f"{column} IN ({', '.join(_literal(str(v)) for v in values)})"


def _length(column: str, low: int, high: int) -> str:
    return f"char_length({column}) BETWEEN {low} AND {high}"


_APP_CHANNELS = [c.value for c in ReportChannel if c in APP_REPORT_CHANNELS]
_DEVICE_GPS = ReportLocationSource.DEVICE_GPS.value


def upgrade() -> None:
    op.add_column(
        "report",
        sa.Column(
            "location_source",
            sa.Text(),
            nullable=False,
            server_default=_DEVICE_GPS,
            comment="How the location was obtained (Requirements 4.1, 4.5)",
        ),
    )
    op.alter_column("report", "location_source", server_default=None)
    op.execute(
        "UPDATE report SET location_source = CASE"
        f" WHEN channel = {_literal(ReportChannel.CALL_CENTRE.value)}"
        f" THEN {_literal(ReportLocationSource.CAPTURED_BY_OPERATOR.value)}"
        f" WHEN {_in('channel', _APP_CHANNELS)} THEN {_literal(_DEVICE_GPS)}"
        f" ELSE {_literal(ReportLocationSource.SHARED_THROUGH_CHANNEL.value)} END"
    )
    op.add_column(
        "report",
        sa.Column("reporter_subject", sa.Text(), nullable=True, comment="OIDC subject of a registered reporter (4.7)"),
    )
    op.add_column(
        "report",
        sa.Column(
            "idempotency_key",
            sa.Text(),
            nullable=True,
            comment="Device local Report id or channel session/message id; unique per channel",
        ),
    )
    op.add_column(
        "report",
        sa.Column("channel_contact", sa.Text(), nullable=True, comment="Number or channel id replies are sent to"),
    )
    op.add_column(
        "report",
        sa.Column("captured_by", sa.Text(), nullable=True, comment="Call-centre agent who captured the Report"),
    )
    op.create_check_constraint(
        op.f("ck_report_location_source"), "report", _in("location_source", ReportLocationSource)
    )
    op.create_check_constraint(
        op.f("ck_report_app_channel_device_gps"),
        "report",
        f"({_in('channel', _APP_CHANNELS)}) = (location_source = {_literal(_DEVICE_GPS)})",
    )
    op.create_check_constraint(
        op.f("ck_report_reporter_subject_length"), "report", _length("reporter_subject", 1, 255)
    )
    op.create_check_constraint(
        op.f("ck_report_idempotency_key_length"), "report", _length("idempotency_key", 1, 255)
    )
    op.create_check_constraint(op.f("ck_report_channel_contact_length"), "report", _length("channel_contact", 1, 64))
    op.create_check_constraint(op.f("ck_report_captured_by_length"), "report", _length("captured_by", 1, 255))
    op.create_index(
        op.f("uq_report_channel_idempotency_key"),
        "report",
        ["channel", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.create_index(
        op.f("ix_report_reporter_subject"),
        "report",
        ["reporter_subject"],
        postgresql_where=sa.text("reporter_subject IS NOT NULL"),
    )

    op.create_table(
        "report_photo",
        sa.Column("report_id", sa.Uuid(), sa.ForeignKey("report.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False, unique=True),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.LargeBinary(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False, comment="Embedded capture timestamp"),
        sa.Column("location", wgs84_geometry("POINT"), nullable=False, comment="Embedded GPS location"),
        sa.PrimaryKeyConstraint("report_id", "position", name=op.f("pk_report_photo")),
        sa.CheckConstraint("position BETWEEN 1 AND 5", name="position"),
        sa.CheckConstraint(_length("storage_key", 1, 512), name="storage_key_length"),
        sa.CheckConstraint(_length("content_type", 1, 100), name="content_type_length"),
        sa.CheckConstraint("byte_size > 0", name="byte_size_positive"),
        sa.CheckConstraint("octet_length(sha256) = 32", name="sha256_length"),
    )

    op.create_table(
        "report_intake_day",
        sa.Column("received_day", sa.Date(), primary_key=True, comment="SAST calendar day"),
        sa.Column("received_count", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("received_count >= 0", name="received_count_non_negative"),
    )

    op.create_table(
        "report_intake",
        sa.Column(
            "report_id", sa.Uuid(), sa.ForeignKey("report.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("received_day", sa.Date(), nullable=False),
        sa.Column("day_sequence", sa.BigInteger(), nullable=False, comment="Position among the day's Reports"),
        sa.Column("tier", sa.SmallInteger(), nullable=False, comment="Daily-volume tier (Requirements 19.3-19.5)"),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("handoff_deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("handed_off_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.UniqueConstraint("received_day", "day_sequence", name=op.f("uq_report_intake_received_day")),
        sa.CheckConstraint("day_sequence >= 1", name="day_sequence_positive"),
        sa.CheckConstraint("tier BETWEEN 1 AND 3", name="tier"),
        sa.CheckConstraint("handoff_deadline >= received_at", name="deadline_after_receipt"),
        sa.CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        sa.CheckConstraint("handed_off_at IS NULL OR handed_off_at >= received_at", name="handed_off_after_receipt"),
        sa.CheckConstraint(_length("last_error", 1, 2000), name="last_error_length"),
    )
    op.create_index(
        op.f("ix_report_intake_pending_deadline"),
        "report_intake",
        ["handoff_deadline", "received_day", "day_sequence"],
        postgresql_where=sa.text("handed_off_at IS NULL"),
    )

    # Existing Reports: linked ones were handed off at receipt; unlinked ones are due now.
    op.execute(
        """
        INSERT INTO report_intake (report_id, received_day, day_sequence, tier, received_at,
                                   handoff_deadline, next_attempt_at, handed_off_at)
        SELECT id, day, row_number() OVER (PARTITION BY day ORDER BY received_at, id), 1, received_at,
               received_at, received_at, CASE WHEN incident_id IS NOT NULL THEN received_at END
        FROM (SELECT id, incident_id, received_at,
                     (received_at AT TIME ZONE 'Africa/Johannesburg')::date AS day FROM report) AS r
        """
    )
    op.execute(
        "INSERT INTO report_intake_day (received_day, received_count)"
        " SELECT received_day, count(*) FROM report_intake GROUP BY received_day"
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_report_intake_pending_deadline"), table_name="report_intake")
    op.drop_table("report_intake")
    op.drop_table("report_intake_day")
    op.drop_table("report_photo")
    op.drop_index(op.f("ix_report_reporter_subject"), table_name="report")
    op.drop_index(op.f("uq_report_channel_idempotency_key"), table_name="report")
    for name in (
        "ck_report_captured_by_length",
        "ck_report_channel_contact_length",
        "ck_report_idempotency_key_length",
        "ck_report_reporter_subject_length",
        "ck_report_app_channel_device_gps",
        "ck_report_location_source",
    ):
        op.drop_constraint(op.f(name), "report", type_="check")
    for column in ("captured_by", "channel_contact", "idempotency_key", "reporter_subject", "location_source"):
        op.drop_column("report", column)
