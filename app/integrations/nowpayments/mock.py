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


# Respuesta REAL autenticada de GET /merchant/coins (v1.4.1, producción del
# socio): la clave es «selectedCurrencies» y los valores llegan en MAYÚSCULAS
# con la red en el sufijo (USDCARC20 → USDC en ARC20, USDTOPBNB → USDT en
# opBNB…). El parser la normaliza a minúsculas sin perder la red.
MOCK_SELECTED_CURRENCIES = [
    "TRVL",
    "USDCARC20",
    "CHIPARB",
    "USDTOPBNB",
    "GBSC",
    "KTABASE",
    "ASTERBSC",
    "OKB",
    "USDTARC20",
]


class MockNowPaymentsClient:
    """Misma interfaz que NowPaymentsClient. Estados y montos deterministas."""

    # Formas de respuesta de /merchant/coins observadas/verificadas:
    # "selected" → {"selectedCurrencies": [...]} (forma REAL autenticada,
    #             v1.4.1: valores en MAYÚSCULAS, con redes en el sufijo)
    # "dict"    → {"currencies": [...]} (forma oficial de /currencies)
    # "bare"    → ["btc", ...] (array plano — antes rompía el parseo)
    # "objects" → [{"currency": "btc"}, ...] (objetos por elemento)
    # "empty"   → {"currencies": []} (vacío REAL del comercio)
    # "unknown" → forma NO reconocida (NpParseError: ilegible, no vacío)
    # "error"   → HTTP 500 (error de la API, distinto de vacío)
    def __init__(self, ipn_secret: str = "mock-ipn-secret", min_amount: float = 2.0):
        self.ipn_secret = ipn_secret
        self.min_amount = min_amount
        self._invoices: dict[str, dict] = {}
        self._payments: dict[str, dict] = {}
        self._payments_by_invoice: dict[str, list[str]] = {}  # v1.6.6: VARIOS pagos por factura
        self._created_seq: dict[str, int] = {}  # v1.6.6: orden determinista de creación
        self.expire_immediately: bool = False
        # v1.6.0: modela la página alojada real — el pago NO existe hasta
        # que el cliente elige la criptomoneda en la página de NOWPayments.
        # False (por defecto) crea el pago al crear la factura (pruebas de
        # IPN históricas); True exige llamar a choose_currency_on_page().
        self.defer_invoice_payment: bool = False
        self.merchant_coins_mode: str = "dict"
        self.fail_currencies: bool = False   # /currencies público falla (red)
        # v1.6.7: credenciales JWT SIMULADAS del panel. Por defecto presentes
        # (conserva la semántica v1.6.6 en las pruebas existentes); los tests
        # de la arquitectura sin email/contraseña las quitan explícitamente
        # con clear_jwt_credentials().
        self._auth_email = "mock-panel@example.invalid"
        self._auth_password = "mock-panel-pass"
        # v1.6.7: POST /invoice-payment del mock puede fallar (p. ej. moneda
        # bajo el mínimo) para probar el fallback a factura simple.
        self.fail_invoice_payment: bool = False

    # ---------------- credenciales JWT simuladas (v1.6.7) ----------------

    @property
    def has_jwt_credentials(self) -> bool:
        """Misma interfaz que NowPaymentsClient: True si hay credenciales
        simuladas configuradas (por defecto sí, para las pruebas v1.6.6)."""
        return bool(self._auth_email and self._auth_password)

    def set_jwt_credentials(self, email: str, password: str) -> None:
        self._auth_email = email
        self._auth_password = password

    def clear_jwt_credentials(self) -> None:
        """Simula la VPS SIN email/contraseña del panel (postura v1.6.7)."""
        self._auth_email = ""
        self._auth_password = ""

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
    ) -> NpInvoice:
        iid = f"mock_inv_{uuid.uuid4().hex[:12]}"
        pid = None if self.defer_invoice_payment else f"mock_pay_{uuid.uuid4().hex[:12]}"
        self._invoices[iid] = {
            "id": iid,
            "payment_id": pid,
            "status": "waiting",
            "price_amount": float(price_amount),
            "price_currency": price_currency,
            "pay_currency": pay_currency,
            "order_id": order_id,
        }
        if pid is not None:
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
            # v1.6.6: el listado por invoiceId también ve el pago directo.
            self._payments_by_invoice.setdefault(iid, []).append(pid)
            self._created_seq[pid] = len(self._created_seq)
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

    async def create_payment(
        self,
        *,
        price_amount: float,
        price_currency: str = "usd",
        pay_currency: str,
        order_id: str,
        order_description: str | None = None,
        ipn_callback_url: str | None = None,
    ) -> NpPayment:
        """POST /payment — pago directo (v1.2.0): devuelve payment_id + pay_address.

        Igual que la API real: el pago se puede verificar con GET /payment/{id}
        sin necesidad de webhooks.
        """
        pid = f"mock_pay_{uuid.uuid4().hex[:12]}"
        self._payments[pid] = {
            "payment_id": pid,
            "invoice_id": None,
            "payment_status": "waiting",
            "price_amount": float(price_amount),
            "price_currency": price_currency,
            "pay_amount": round(float(price_amount) * 62500.0, 8),
            "pay_currency": pay_currency,
            "actually_paid": None,
            "outcome_amount": None,
            "outcome_currency": None,
            "order_id": order_id,
            "pay_address": f"mock_{pay_currency}_addr_{uuid.uuid4().hex[:10]}",
        }
        pay = self._payments[pid]
        return NpPayment(
            payment_id=pid,
            invoice_id=None,
            payment_status="waiting",
            status="waiting",
            price_amount=pay["price_amount"],
            price_currency=price_currency,
            pay_amount=pay["pay_amount"],
            pay_currency=pay_currency,
            actually_paid=None,
            outcome_amount=None,
            outcome_currency=None,
            order_id=order_id,
            raw={"mock": True, "pay_address": pay["pay_address"]},
        )

    async def create_payment_from_invoice(
        self,
        *,
        invoice_id: str,
        pay_currency: str,
        order_description: str | None = None,
        customer_email: str | None = None,
    ) -> NpPayment:
        """POST /invoice-payment (v1.6.7): crea el pago DE la factura con una
        moneda concreta y devuelve el payment_id desde la creación — igual
        que la API real: después se verifica con GET /payment/{id} sin JWT."""
        inv = self._invoices.get(invoice_id)
        if not inv:
            raise NpError(f"Factura mock no encontrada: {invoice_id}", status_code=404)
        if self.fail_invoice_payment:
            raise NpError(
                "NOWPayments 400 en POST /invoice-payment: PAYMENT_MIN_AMOUNT error",
                status_code=400,
            )
        pid = self._create_invoice_payment(invoice_id, (pay_currency or "btc").lower())
        inv["payment_id"] = pid
        inv["pay_currency"] = (pay_currency or "btc").lower()
        pay = self._payments[pid]
        return NpPayment(
            payment_id=pid,
            invoice_id=invoice_id,
            payment_status=pay["payment_status"],
            status=pay["payment_status"],
            price_amount=pay["price_amount"],
            price_currency=pay["price_currency"],
            pay_amount=pay["pay_amount"],
            pay_currency=pay["pay_currency"],
            actually_paid=pay["actually_paid"],
            outcome_amount=pay["outcome_amount"],
            outcome_currency=pay["outcome_currency"],
            order_id=pay["order_id"],
            raw={"mock": True, "endpoint": "/invoice-payment"},
        )

    async def get_invoice(self, invoice_id: str) -> NpPayment:  # pragma: no cover
        """ELIMINADO (v1.2.0): GET /invoice/{id} no existe en la API real.
        Se mantiene el stub para evidenciar el error de programación."""
        raise NpError(
            "Mock: GET /invoice/{id} no existe en la API real (v1.2.0); "
            "usa GET /payment/{payment_id}",
            status_code=404,
        )

    def choose_currency_on_page(self, invoice_id: str, currency: str = "btc") -> str | None:
        """v1.6.0: simula que el cliente elige la criptomoneda en la PÁGINA
        alojada de NOWPayments (fuera de Telegram): la pasarela crea el pago
        de la factura. Devuelve el payment_id (o None si ya existía/no existe
        la factura)."""
        inv = self._invoices.get(invoice_id)
        if not inv:
            return None
        if inv.get("payment_id"):
            return inv["payment_id"]
        pid = self._create_invoice_payment(invoice_id, currency)
        inv["payment_id"] = pid
        inv["pay_currency"] = currency
        return pid

    def _create_invoice_payment(self, invoice_id: str, currency: str = "btc", *,
                                status: str = "waiting", actually_paid: float = 0.0) -> str:
        """v1.6.6: crea UN pago de la factura (una fila por selección de
        moneda, como la página alojada real). Registra el orden de creación
        para el listado oficial (desc por created_at)."""
        inv = self._invoices[invoice_id]
        pid = f"mock_pay_{uuid.uuid4().hex[:12]}"
        self._payments[pid] = {
            "payment_id": pid,
            "invoice_id": invoice_id,
            "payment_status": status,
            "price_amount": inv["price_amount"],
            "price_currency": inv.get("price_currency") or "usd",
            "pay_amount": round(float(inv["price_amount"]) * 62500.0, 8),
            "pay_currency": currency,
            "actually_paid": actually_paid,
            "outcome_amount": actually_paid,
            "outcome_currency": "usd",
            "order_id": inv.get("order_id") or "",
        }
        self._payments_by_invoice.setdefault(invoice_id, []).append(pid)
        self._created_seq[pid] = len(self._created_seq)
        return pid

    def add_invoice_payment(self, invoice_id: str, status: str, *, currency: str = "btc",
                            actually_paid: float | None = None) -> str:
        """v1.6.6 (BUG-02): añade un pago EXTRA a la factura (segundo intento
        del cliente en la página alojada) para probar el manejo de varias
        transacciones por invoiceId."""
        inv = self._invoices[invoice_id]
        pid = self._create_invoice_payment(
            invoice_id, currency, status=status,
            actually_paid=float(actually_paid) if actually_paid is not None else 0.0,
        )
        inv.setdefault("extra_payment_ids", []).append(pid)
        return pid

    async def list_payments_by_invoice(
        self, invoice_id: str, *, limit: int = 10
    ) -> list[NpPayment]:
        """v1.6.0: GET /payment/?invoiceId=… del mock: pagos de la factura.

        v1.6.6: puede devolver VARIOS pagos (un intento por selección de
        moneda), del más RECIENTE al más antiguo, como la API oficial."""
        pids = list(reversed(self._payments_by_invoice.get(invoice_id, [])))[:max(1, int(limit))]
        out: list[NpPayment] = []
        for pid in pids:
            pay = dict(self._payments[pid])
            out.append(
                NpPayment(
                    payment_id=pay["payment_id"],
                    invoice_id=invoice_id,
                    payment_status=pay.get("payment_status"),
                    status=pay.get("payment_status"),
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
            )
        return out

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
        """GET /merchant/coins con las formas REALES observadas (BUG-04/1.4.1)."""
        coins = ["btc", "eth", "usdtbsc", "usdterc20", "usdtton", "trx", "ltc", "xmr"]
        if self.merchant_coins_mode == "selected":
            # Forma REAL autenticada (v1.4.1): mayúsculas + selectedCurrencies.
            return NpCurrencies(
                currencies=[c.lower() for c in MOCK_SELECTED_CURRENCIES],
                raw={"selectedCurrencies": list(MOCK_SELECTED_CURRENCIES)},
            )
        if self.merchant_coins_mode == "bare":
            return NpCurrencies(currencies=coins, raw={"list": True})
        if self.merchant_coins_mode == "objects":
            return NpCurrencies(
                currencies=coins,
                raw={"currencies": [{"currency": c} for c in coins]},
            )
        if self.merchant_coins_mode == "empty":
            return NpCurrencies(currencies=[], raw={"currencies": []})
        if self.merchant_coins_mode == "unknown":
            # Simula lo que hace el cliente REAL ante una forma desconocida:
            # la API respondió (quizá con monedas), pero no se pudo interpretar.
            from app.integrations.nowpayments.schemas import NpParseError

            raise NpParseError(
                "/merchant/coins: objeto sin lista de monedas reconocible. "
                "Claves recibidas: [monedasHabilitadas] — se esperaba una de: "
                "currencies, selectedCurrencies, coins"
            )
        if self.merchant_coins_mode == "error":
            raise NpError("NOWPayments 500 en GET /merchant/coins: error interno", status_code=500)
        return NpCurrencies(currencies=coins, raw={"currencies": coins})

    async def get_currencies(self) -> NpCurrencies:
        """GET /currencies (público): lista general de la pasarela."""
        if self.fail_currencies:
            raise NpError("Error de conexión con NOWPayments: red caída", status_code=None)
        coins = ["btc", "eth", "usdtbsc", "usdterc20", "usdtton", "usdtmatic",
                 "usdtarb", "usdtsol", "trx", "ltc", "xmr", "sol", "avax",
                 "bnbbsc", "doge", "ton", "usdc", "dai", "xrp", "cro"]
        return NpCurrencies(currencies=coins, raw={"currencies": coins})

    # ---------------- utilidades de prueba ----------------

    def settle_payment(self, payment_id: str, status: str, *, actually_paid: float | None = None) -> None:
        """Fija el estado de un pago directo (sin pasar por IPN), como haría
        la red real al confirmar la transacción. Para pruebas del flujo sin
        dominio público, donde la conciliación es por consulta (GET /payment)."""
        pay = self._payments[payment_id]
        pay["payment_status"] = status
        if actually_paid is not None:
            pay["actually_paid"] = float(actually_paid)
            pay["outcome_amount"] = float(actually_paid)

    def payment_address(self, payment_id: str) -> str | None:
        return (self._payments.get(payment_id) or {}).get("pay_address")

    def build_ipn_payload(self, invoice_id: str, status: str, *, actually_paid: float | None = None) -> tuple[dict, str]:
        """Fabrica un payload IPN firmado con el algoritmo oficial."""
        inv = self._invoices.get(invoice_id)
        if not inv:
            raise KeyError(f"Factura mock inexistente: {invoice_id}")
        # v1.6.0: si el pago aún no existe (moneda no elegida en la página),
        # se materializa aquí como haría la pasarela al notificar.
        if not inv.get("payment_id"):
            self.choose_currency_on_page(invoice_id)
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

    def ipn_payload_for_payment(self, payment_id: str, status: str, *, actually_paid: float | None = None) -> tuple[dict, str]:
        """v1.6.7: payload IPN firmado para UN payment_id concreto (una factura
        puede tener VARIOS pagos: reintento del cliente en la página). Igual
        que la API real, el callback informa payment_id + invoice_id."""
        pay = self._payments.get(payment_id)
        if not pay:
            raise KeyError(f"Pago mock inexistente: {payment_id}")
        if actually_paid is not None:
            pay["actually_paid"] = float(actually_paid)
            pay["outcome_amount"] = float(actually_paid)
        pay["payment_status"] = status
        payload = {
            "invoice_id": pay["invoice_id"],
            "payment_id": payment_id,
            "payment_status": status,
            "price_amount": pay["price_amount"],
            "price_currency": pay["price_currency"],
            "pay_currency": pay["pay_currency"],
            "actually_paid": pay["actually_paid"] or 0,
            "outcome_amount": pay["outcome_amount"] or 0,
            "outcome_currency": "usd",
            "order_id": pay["order_id"] or "",
            "purchase_id": f"pc_{uuid.uuid4().hex[:8]}",
        }
        signature = compute_ipn_signature(payload, self.ipn_secret)
        return payload, signature


def build_mock_np_client(ipn_secret: str = "mock-ipn-secret") -> MockNowPaymentsClient:
    return MockNowPaymentsClient(ipn_secret=ipn_secret)


# Re-export para tipado consistente
assert issubclass(NowPaymentsClient, object)
