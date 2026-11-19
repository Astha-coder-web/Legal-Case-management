"""Razorpay payment gateway service.

All Razorpay API interactions go through this module.  Route handlers must
not import razorpay directly.

The service operates in test mode by default.  Set RAZORPAY_MODE=live in
the environment (and supply live credentials) to process real transactions.

If credentials are not configured the service raises RazorpayNotConfigured so
the application can still start and serve non-payment routes.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from decimal import Decimal
from typing import Any

from backend import config

logger = logging.getLogger(__name__)


class RazorpayNotConfigured(Exception):
    """Raised when Razorpay credentials are missing."""


class RazorpayError(Exception):
    """Raised for Razorpay API or validation errors."""


class RazorpayService:
    """Thin wrapper around the Razorpay Python SDK."""

    def __init__(self) -> None:
        if not config.RAZORPAY_KEY_ID or not config.RAZORPAY_KEY_SECRET:
            raise RazorpayNotConfigured(
                "Razorpay credentials are not configured. "
                "Set RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET in backend/.env."
            )
        try:
            import razorpay  # type: ignore[import]
        except ImportError as exc:
            raise RazorpayNotConfigured(
                "razorpay package is not installed. "
                "Run: pip install razorpay"
            ) from exc

        self._client = razorpay.Client(
            auth=(config.RAZORPAY_KEY_ID, config.RAZORPAY_KEY_SECRET)
        )
        logger.info("Razorpay service initialised (mode=%s).", config.RAZORPAY_MODE)

    # ------------------------------------------------------------------
    # Order creation
    # ------------------------------------------------------------------

    def create_order(
        self,
        amount_paise: int,
        currency: str,
        receipt: str,
        notes: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Create a Razorpay order and return the full order object.

        Parameters
        ----------
        amount_paise:
            Amount in the smallest currency unit (paise for INR).
        currency:
            ISO 4217 currency code, e.g. "INR".
        receipt:
            Internal reference stored on the Razorpay order (max 40 chars).
        notes:
            Optional key-value metadata attached to the order.
        """
        if amount_paise <= 0:
            raise RazorpayError("Payment amount must be greater than zero.")
        if len(currency) != 3:  # noqa: PLR2004
            raise RazorpayError("Currency must be a 3-letter ISO 4217 code.")

        payload: dict[str, Any] = {
            "amount": amount_paise,
            "currency": currency,
            "receipt": receipt[:40],
            "payment_capture": 1,
        }
        if notes:
            payload["notes"] = notes

        try:
            order = self._client.order.create(data=payload)
        except Exception as exc:
            logger.error("Razorpay order creation failed: %s", exc)
            raise RazorpayError(f"Could not create payment order: {exc}") from exc

        logger.info(
            "Razorpay order created: id=%s amount=%d %s",
            order.get("id"),
            amount_paise,
            currency,
        )
        return order

    # ------------------------------------------------------------------
    # Signature verification
    # ------------------------------------------------------------------

    def verify_payment_signature(
        self,
        razorpay_order_id: str,
        razorpay_payment_id: str,
        razorpay_signature: str,
    ) -> bool:
        """Verify the HMAC-SHA256 signature returned by Razorpay Checkout.

        Uses constant-time comparison to prevent timing attacks.
        """
        message = f"{razorpay_order_id}|{razorpay_payment_id}"
        expected = hmac.new(
            config.RAZORPAY_KEY_SECRET.encode("utf-8"),
            message.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, razorpay_signature)

    def verify_webhook_signature(
        self, raw_body: bytes, razorpay_signature: str
    ) -> bool:
        """Verify an inbound webhook signature against RAZORPAY_WEBHOOK_SECRET."""
        if not config.RAZORPAY_WEBHOOK_SECRET:
            raise RazorpayError("RAZORPAY_WEBHOOK_SECRET is not configured.")
        expected = hmac.new(
            config.RAZORPAY_WEBHOOK_SECRET.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, razorpay_signature)

    # ------------------------------------------------------------------
    # Payment fetch
    # ------------------------------------------------------------------

    def fetch_payment(self, razorpay_payment_id: str) -> dict[str, Any]:
        try:
            return self._client.payment.fetch(razorpay_payment_id)
        except Exception as exc:
            raise RazorpayError(f"Could not fetch payment: {exc}") from exc


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_service: RazorpayService | None = None


def get_razorpay_service() -> RazorpayService:
    """Return the shared RazorpayService instance.

    Raises RazorpayNotConfigured if credentials are absent.
    """
    global _service
    if _service is None:
        _service = RazorpayService()
    return _service


def reset_razorpay_service(service: RazorpayService | None = None) -> None:
    """Replace the singleton — used in tests."""
    global _service
    _service = service
