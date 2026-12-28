"""Idempotency-Key helper a connector write route can depend on."""

from app.idempotency import require_idempotency

__all__ = ["require_idempotency"]
