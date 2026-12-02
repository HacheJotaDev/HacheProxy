"""Regresiones v1.6.1 — BUG de factura NOWPayments (HTTP 400 real).

Incidente real observado en producción con v1.6.0:
    HTTP 400 en POST /invoice: fixed_rate is not allowed.

Causa raíz (contrastado con la documentación oficial de Create Invoice):
el cuerpo enviaba el campo «fixed_rate», que NO existe en ese endpoint (los
campos oficiales son price_amount, price_currency, pay_currency (opcional),
ipn_callback_url, order_id, order_description, success_url, cancel_url,
partially_paid_url, is_fixed_rate, is_fee_paid_by_user).

Correcciones cubiertas aquí:
1. Reproducción EXACTA del HTTP 400 y contrato del cuerpo de la solicitud
   (solo campos oficiales; nunca «fixed_rate»).
2. Notificaciones del notificador SIN etiquetas HTML (el notificador envía
   texto plano: «<b>» se veía literalmente en las alertas administrativas).
3. HTTP 4xx = SOLICITUD inválida, no «pasarela no disponible»: mensaje
   preciso al cliente y causa exacta al administrador.

Sin cobros reales: transporte mock para el cliente real (sin red) y
simuladores para el flujo completo.
"""

from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import select

from app.db.models import Order, Payment
from app.integrations.nowpayments import NpError
from app.integrations.nowpayments.client import NowPaymentsClient
from app.integrations.nowpayments.mock import MockNowPaymentsClient
from tests.conftest import seed_catalog
from tests.integration.tg_client import make_client

# Campos documentados por Create Invoice (colección API oficial):
# https://documenter.getpostman.com/view/7907941/2s93JusNJt
CAMPOS_OFICIALES_INVOICE = {
    "price_amount",
    "price_currency",
    "pay_currency",
    "ipn_callback_url",
    "order_id",
    "order_description",
    "success_url",
    "cancel_url",
    "partially_paid_url",
    "is_fixed_rate",
    "is_fee_paid_by_user",
}


def _cliente_real_con_transport(captures: dict, status: int, respuesta: dict) -> NowPaymentsClient:
    """Cliente REAL con transporte mock: sin red, sin cobros.

    Captura la petición exacta (path, headers y cuerpo JSON) y devuelve la
    respuesta programada (p. ej. el 400 observado).
    """

    def handler(request: httpx.Request) -> httpx.Response:
        captures["path"] = request.url.path
        captures["api_key"] = request.headers.get("x-api-key")
        captures["body"] = json.loads(request.content)
        return httpx.Response(status, json=respuesta)

    client = NowPaymentsClient(api_key="clave-de-prueba-sin-red")
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="https://api.nowpayments.io/v1",
        headers={"x-api-key": "clave-de-prueba-sin-red"},
        timeout=5.0,
    )
    return client


async def test_reproduccion_exacta_del_400_y_contrato_del_cuerpo():
    """Reproduce EXACTAMENTE el HTTP 400 observado y valida el contrato.

    Con el cuerpo de v1.6.0 (campo «fixed_rate») la API real respondía 400
    «fixed_rate is not allowed». El cuerpo de v1.6.1 usa SOLO campos
    oficiales: jamás vuelve a contener «fixed_rate».
    """
    captures: dict = {}
    client = _cliente_real_con_transport(
        captures, 400, {"message": "fixed_rate is not allowed"}
    )
    try:
        with pytest.raises(NpError) as excinfo:
            await client.create_invoice(
                price_amount=4.0,
                price_currency="usd",
                order_id="HJ-20261201-0001",
                order_description="HacheProxy — pedido HJ-20261201-0001",
                ipn_callback_url="https://ejemplo.example/ipn/token",
            )
        # La reproducción del error observado: 400 + mensaje exacto.
        assert "400" in str(excinfo.value)
        assert "fixed_rate is not allowed" in str(excinfo.value)
        assert excinfo.value.status_code == 400

        # Contrato de la solicitud: POST /invoice, autenticado, SOLO campos
        # oficiales y SIN el campo que provocó el 400.
        assert captures["path"] == "/v1/invoice"
        assert captures["api_key"] == "clave-de-prueba-sin-red"
        body = captures["body"]
        assert "fixed_rate" not in body, "el campo que causó el 400 real sigue en el cuerpo"
        assert set(body) <= CAMPOS_OFICIALES_INVOICE, body
        assert body["price_amount"] == 4.0
        assert body["price_currency"] == "usd"
        assert body["order_id"] == "HJ-20261201-0001"
        assert body["ipn_callback_url"] == "https://ejemplo.example/ipn/token"
        # La moneda NO se preasigna: se elige en la página de la factura.
        assert "pay_currency" not in body
    finally:
        await client.aclose()


async def test_cuerpo_sin_campos_opcionales_no_incluidos():
    """Sin URL de retorno ni IPN, el cuerpo no incluye esos campos; con la
    respuesta válida el cliente parsea la factura alojada."""
    captures: dict = {}
    client = _cliente_real_con_transport(
        captures,
        200,
        {
            "id": "6590000001",
            "invoice_url": "https://nowpayments.io/payment/?iid=6590000001",
            "order_id": "HJ-20261201-0002",
            "price_amount": "4",
            "price_currency": "usd",
            "pay_currency": None,
        },
    )
    try:
        invoice = await client.create_invoice(
            price_amount=4.0,
            price_currency="usd",
            order_id="HJ-20261201-0002",
        )
        body = captures["body"]
        # Los opcionales no enviados no aparecen (la API real los rechaza si
        # llegan vacíos: nada de "", null ni claves vacías).
        for ausente in ("ipn_callback_url", "success_url", "cancel_url", "pay_currency"):
            assert ausente not in body, body
        assert set(body) <= CAMPOS_OFICIALES_INVOICE
        assert invoice.invoice_id == "6590000001"
        assert invoice.invoice_url == "https://nowpayments.io/payment/?iid=6590000001"
        assert invoice.pay_currency is None  # se elige en la página
    finally:
        await client.aclose()


# ----------------------------------------------------- flujo completo con el 400


class PasarelaQueRechaza400(MockNowPaymentsClient):
    """Reproduce el incidente real v1.6.0: 400 «fixed_rate is not allowed».

    Además captura los kwargs que el servicio pasa a create_invoice para
    validar el contrato también a nivel de servicio.
    """

    def __init__(self):
        super().__init__(ipn_secret="test-ipn-secret", min_amount=2.0)
        self.kwargs = None

    async def create_invoice(self, **kwargs):
        self.kwargs = kwargs
        raise NpError(
            "NOWPayments 400 en POST /invoice: fixed_rate is not allowed",
            status_code=400,
        )


async def test_400_en_el_flujo_solicitud_invalida_no_pasarela_caida(env, monkeypatch):
    """Con el 400 real: mensaje de SOLICITUD inválida (no «pasarela no
    disponible»), alerta administrativa con la causa exacta y sin <b>
    literal, pedido cancelado y nada cobrado."""
    await seed_catalog(env)
    pasarela = PasarelaQueRechaza400()
    env.container.np = pasarela

    client = await make_client(env, monkeypatch, 501)
    await client.start()
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")
    await client.press("Elegir cantidad")
    for _ in range(4):  # 5 GB
        await client.press("+")
    await client.press("Cotizar")
    await client.press("Confirmar pedido")

    # Contrato a nivel de servicio: sin «fixed_rate» en la llamada.
    assert pasarela.kwargs is not None
    assert "fixed_rate" not in pasarela.kwargs, pasarela.kwargs

    # Cliente: solicitud inválida, NO el genérico de pago no disponible.
    # v1.8.4 (marca blanca): la causa exacta vive en el panel del admin.
    text = client.text()
    assert "No hemos podido iniciar tu pago" in text
    assert "no está disponible" not in text
    assert "no se ha cobrado nada" in text

    # Admin: causa exacta del 400 y SIN etiquetas HTML literales.
    alerts = [m for m in env.notifier.admin_messages if "Pago no aprobado" in m]
    assert alerts, env.notifier.admin_messages
    assert "HTTP 400" in alerts[0]
    assert "fixed_rate is not allowed" in alerts[0]
    assert "<b>" not in alerts[0] and "</b>" not in alerts[0]

    # Comercial: pedido cancelado, sin factura a medias, nada cobrado.
    async with env.sm() as session:
        order = (await session.execute(select(Order))).scalars().one()
        assert order.status == "cancelled"
        assert (await session.execute(select(Payment))).scalars().first() is None


# ------------------------------------- notificaciones sin HTML (contrato general)


async def test_ninguna_notificacion_contiene_etiquetas_html():
    """Contrato del notificador: envía TEXTO PLANO. Ninguna llamada a
    admin_alert/user_message puede contener etiquetas HTML (con v1.6.0 el
    admin veía literalmente «<b>» en las alertas). Escaneo estático de todo
    el código fuente, como el listado de endpoints autorizados del cliente.
    """
    import pathlib
    import re

    prohibidas = ("<b>", "</b>", "<i>", "</i>", "<code>", "<a href", "<u>")
    llamadas = 0
    for f in pathlib.Path("app").rglob("*.py"):
        if "__pycache__" in str(f):
            continue
        src = f.read_text()
        for m in re.finditer(r"notifier\.(admin_alert|user_message)\(", src):
            # Solo la llamada completa (paréntesis balanceados), sin el
            # código que la sigue (puede contener HTML legítimo de la UI).
            depth = 0
            end = None
            for k in range(m.end() - 1, len(src)):
                if src[k] == "(":
                    depth += 1
                elif src[k] == ")":
                    depth -= 1
                    if depth == 0:
                        end = k + 1
                        break
            assert end, f"{f}: llamada al notifier sin cerrar"
            llamadas += 1
            for tag in prohibidas:
                assert tag not in src[m.start() : end], f"{f}: HTML {tag!r} en una notificación"
    assert llamadas >= 10, "el escaneo debería cubrir las llamadas existentes"
