from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

ROW_ID = 1

WAITING = "waiting"  # nobody was told yet
SENDING = "sending"  # a call to the receiver is on its way, or was cut off
ALERTED = "alerted"  # the receiver accepted the alert


class AlertSettings(Base):
    """One row while alerts are on. The address itself is a secret, so it is in ``install_secrets``."""

    __tablename__ = "alert_settings"
    __table_args__ = (CheckConstraint(f"id = {ROW_ID}", name="ck_alert_settings_one_row"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AlertIncident(Base):
    """One time that an integration stopped working. The row goes away when nothing is left to send."""

    __tablename__ = "alert_incidents"
    __table_args__ = (
        Index(
            "uq_alert_incidents_one_open",
            "integration_id",
            unique=True,
            postgresql_where=text("recovered_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    integration_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("integrations.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    fix_hint: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default=WAITING)
    # True when the receiver may have heard of this failure without a clear answer. Then it hears the end too.
    maybe_told: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # The number of the delivery that may run now. An older job that comes back does nothing.
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recovered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
