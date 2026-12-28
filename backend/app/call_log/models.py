from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.request_id import MAX_REQUEST_ID_LENGTH

MAX_METHOD_LENGTH = 16


class ApiCall(Base):
    """One API call.

    ``key_id`` and ``integration_id`` are not foreign keys: a row outlives the key and the
    integration, and a call may name an integration that does not exist.
    """

    __tablename__ = "api_call_log"
    __table_args__ = (
        Index("ix_api_call_log_time", "time"),
        Index("ix_api_call_log_key_id_time", "key_id", "time"),
        Index("ix_api_call_log_integration_id_time", "integration_id", "time"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    key_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    integration_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    method: Mapped[str] = mapped_column(String(MAX_METHOD_LENGTH), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    request_id: Mapped[str] = mapped_column(String(MAX_REQUEST_ID_LENGTH), nullable=False)
