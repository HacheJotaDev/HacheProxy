"""Mock de NOWPayments — SIMULACIÓN para desarrollo y pruebas.

Reproduce el ciclo de vida de una factura y fabrica payloads IPN firmados con
el mismo algoritmo oficial, para probar la verificación de extremo a extremo
sin dinero real. NO representa una integración real funcionando.
"""

from __future__ import annotations

import uuid

from app.integrations.nowpayments.client import NowPaymentsClient
from app.integrations.nowpayments.ipn import compute_ipn_signature
from app.integrations.nowpayments.schemas import NpCurrencies, NpError, NpInvoice, NpMinAmount, NpPayment


class MockNowPaymentsClient:
    """Misma interfaz que NowPaymentsClient. Estados y montos deterministas."""

    def __init__(self, ipn_secret: str = "mock-ipn-secret", min_amount: float = 2.0):
        self.ipn_secret = ipn_secret
        self.min_amount = min_amount
        self._invoices: dict[str, dict] = {}
        self._payments: dict[str, dict] = {}
        self.expire_immediately: bool = False

    async def aclose(self) -> None:  # pragma: no cover
        return None

    async def create_invoice(
        self,
        *,
        price_amount: float,
        price_currency: str = "usd",
        order_id: str,
        order_description: str | None = None,
        ipn_callback_url: str | None = None,
        success_url: str | None = None,
        cancel_url: str | None = None,
        pay_currency: str | None = None,
        fixed_rate: bool = True,
    ) -> NpInvoice:
        iid = f"mock_inv_{uuid.uuid4().hex[:12]}"
        pid = f"mock_pay_{uuid.uuid4().hex[:12]}"
        self._invoices[iid] = {
            "id": iid,
            "payment_id": pid,
            "status": "waiting",
            "price_amount": float(price_amount),
            "price_currency": price_currency,
            "pay_currency": pay_currency,
            "order_id": order_id,
        }
        self._payments[pid] = {
            "payment_id": pid,
            "invoice_id": iid,
            "payment_status": "waiting",
            "price_amount": float(price_amount),
            "price_currency": price_currency,
            "pay_amount": float(price_amount),
            "pay_currency": pay_currency or "btc",
            "actually_paid": 0.0,
            "outcome_amount": 0.0,
            "outcome_currency": "usd",
            "order_id": order_id,
        }
        return NpInvoice(
            invoice_id=iid,
            invoice_url=f"https://mock.nowpayments.demo/payment/?iid={iid}",
            order_id=order_id,
            price_amount=price_amount,
            price_currency=price_currency,
            pay_currency=pay_currency,
            status="waiting",
            raw={"mock": True},
        )

    async def get_invoice(self, invoice_id: str) -> NpPayment:
        inv = self._invoices.get(invoice_id)
        if not inv:
            raise NpError(f"Factura mock no encontrada: {invoice_id}", status_code=404)
        pay = self._payments.get(inv["payment_id"], {})
        return NpPayment(
            invoice_id=invoice_id,
            payment_id=inv["payment_id"],
            status=inv["status"],
            price_amount=inv["price_amount"],
            price_currency=inv.get("price_currency"),
            pay_amount=pay.get("pay_amount"),
            pay_currency=pay.get("pay_currency"),
            actually_paid=pay.get("actually_paid"),
            outcome_amount=pay.get("outcome_amount"),
            outcome_currency=pay.get("outcome_currency"),
            order_id=inv.get("order_id"),
            raw={"mock": True},
        )

    async def get_payment(self, payment_id: str) -> NpPayment:
        pay = self._payments.get(payment_id)
        if not pay:
            raise NpError(f"Pago mock no encontrado: {payment_id}", status_code=404)
        return NpPayment(
            payment_id=payment_id,
            invoice_id=pay.get("invoice_id"),
            payment_status=pay["payment_status"],
            price_amount=pay.get("price_amount"),
            price_currency=pay.get("price_currency"),
            pay_amount=pay.get("pay_amount"),
            pay_currency=pay.get("pay_currency"),
            actually_paid=pay.get("actually_paid"),
            outcome_amount=pay.get("outcome_amount"),
            outcome_currency=pay.get("outcome_currency"),
            order_id=pay.get("order_id"),
            raw={"mock": True},
        )

    async def get_min_amount(self, currency_from: str = "usd", currency_to: str = "btc") -> NpMinAmount:
        return NpMinAmount(min_amount=self.min_amount, currency_from=currency_from, currency_to=currency_to)

    async def get_merchant_currencies(self) -> NpCurrencies:
        return NpCurrencies(currencies=["btc", "eth", "usdt", "usdc", "xmr", "ton"])

    # ---------------- utilidades de prueba ----------------

    def build_ipn_payload(self, invoice_id: str, status: str, *, actually_paid: float | None = None) -> tuple[dict, str]:
        """Fabrica un payload IPN firmado con el algoritmo oficial."""
        inv = self._invoices.get(invoice_id)
        if not inv:
            raise KeyError(f"Factura mock inexistente: {invoice_id}")
        pay = self._payments.get(inv["payment_id"], {})
        if actually_paid is not None:
            pay["actually_paid"] = float(actually_paid)
            pay["outcome_amount"] = float(actually_paid)
        pay["payment_status"] = status
        inv["status"] = status
        payload = {
            "invoice_id": invoice_id,
            "payment_id": inv["payment_id"],
            "payment_status": status,
            "price_amount": inv["price_amount"],
            "price_currency": inv.get("price_currency") or "usd",
            "pay_currency": pay.get("pay_currency") or "btc",
            "actually_paid": pay.get("actually_paid") or 0,
            "outcome_amount": pay.get("outcome_amount") or 0,
            "outcome_currency": "usd",
            "order_id": inv.get("order_id") or "",
            "purchase_id": f"pc_{uuid.uuid4().hex[:8]}",
        }
        signature = compute_ipn_signature(payload, self.ipn_secret)
        return payload, signature

    def set_status(self, invoice_id: str, status: str, actually_paid: float | None = None) -> None:
        inv = self._invoices[invoice_id]
        inv["status"] = status
        pay = self._payments[inv["payment_id"]]
        pay["payment_status"] = status
        if actually_paid is not None:
            pay["actually_paid"] = float(actually_paid)
            pay["outcome_amount"] = float(actually_paid)


def build_mock_np_client(ipn_secret: str = "mock-ipn-secret") -> MockNowPaymentsClient:
    return MockNowPaymentsClient(ipn_secret=ipn_secret)


# Re-export para tipado consistente
assert issubclass(NowPaymentsClient, object)
