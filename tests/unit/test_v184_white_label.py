"""v1.8.4 — MARCA BLANCA: el bot se presenta como VENDEDOR OFICIAL.

El propietario exige que NADA delate que el bot revende proxies. Este
módulo convierte esa exigencia en contrato ejecutable:

- TEXTOS DEL CLIENTE: constantes de app/bot/texts.py y respuestas canned que
  llegan al chat del cliente SIN «proveedor», «pasarela», «NOWPayments»,
  «HProxy», «reseller» ni «saldo» (la causa real vive en el panel admin).
- FICHA DE PEDIDO: fmt_order NUNCA imprime `review_reason` /
  `failure_reason` (contienen la causa operativa real).
- COTIZACIÓN: las notas internas del motor de precios solo se muestran con
  su traducción comercial; notas desconocidas NO se muestran.
- ENTREGA: fmt_delivery sin identificadores del upstream (plan_id) y sin
  volcados crudos de datos.
- ALERTAS DEL NOTIFICADOR: barrido AST de TODAS las llamadas
  admin_alert/user_message de payments.py, orders.py, purchase.py y
  products.py — ninguna cadena literal menciona «proveedor», marcas de
  terceros ni «pasarela» (hablan de «stock operativo», «aprovisionamiento»
  y «procesador de pagos»: el idioma de una tienda oficial).
"""

from __future__ import annotations

import ast
import pathlib
import re

import pytest

from app.bot import texts
from app.bot.keyboards import SUSPEND_REASONS, TICKET_REPLIES
from app.bot.utils import fmt_delivery, fmt_order, fmt_quote
from app.db.models import Order
from app.services.pricing import Quote

PROYECTO = pathlib.Path(__file__).resolve().parents[2]

# Palabras que NUNCA pueden verse donde llegue el cliente ni en una alerta.
PROHIBIDAS = ("proveedor", "pasarela", "nowpayments", "hproxy", "reseller", "saldo")


def _sin_prohibidas(texto: str, contexto: str) -> None:
    bajo = (texto or "").lower()
    for palabra in PROHIBIDAS:
        assert palabra not in bajo, (
            f"FUGA DE MARCA BLANCA en {contexto}: la palabra «{palabra}» "
            f"aparece en el texto «{texto[:160]}…». El bot debe hablar como "
            "vendedor oficial: nada de upstream, pasarelas ni marcas de "
            "terceros donde pueda llegar un cliente."
        )


# ============================================================ textos del cliente


@pytest.mark.parametrize("constante", [
    "WELCOME", "MENU_TITLE", "LIVE_DISABLED_NOTE", "STORE_PREACTIVATION",
    "PROVIDER_UNAVAILABLE", "CONTACT_LABEL", "FACTURA_NOTE", "ERROR_GENERIC",
    "PAYMENT_REQUEST_INVALID", "PAYMENT_GATEWAY_UNAVAILABLE", "ERROR_RATE_LIMIT",
    "ERROR_BUSY", "NOT_AVAILABLE", "SELECTION_EXPIRED", "PRICE_PENDING",
])
def test_textos_cliente_sin_palabras_prohibidas(constante: str):
    valor = getattr(texts, constante)
    if "{reason}" in valor:
        valor = valor.format(reason="motivo cualquiera")
    _sin_prohibidas(valor, f"texts.{constante}")


def test_textos_de_pago_no_revelan_backend():
    """Los tres fallos de pago leen como tienda oficial, sin «administrador
    fue avisado» ni menciones de infraestructura."""
    for valor in (texts.PAYMENT_REQUEST_INVALID, texts.PAYMENT_GATEWAY_UNAVAILABLE,
                  texts.PROVIDER_UNAVAILABLE):
        assert "administrador" not in valor.lower()
        assert "aviso" not in valor.lower()
        assert "no se ha cobrado nada" in valor.lower() or "no se ha cobrado" in valor


def test_respuestas_canned_de_soporte_y_suspension_sin_fugas():
    for motivo in SUSPEND_REASONS.values():
        _sin_prohibidas(motivo, f"SUSPEND_REASONS[{motivo[:30]}]")
    for cuerpo in TICKET_REPLIES.values():
        _sin_prohibidas(cuerpo, f"TICKET_REPLIES[{cuerpo[:30]}]")


# ============================================================ ficha de pedido


def _order(**extra) -> Order:
    base = dict(
        number="HJ-20261201-AB09", user_id=1, product_id=1,
        provider_product_id="residential-lite", quantity=5, unit_label="GB",
        unit_price_cents=40, subtotal_cents=200, total_cents=200,
    )
    base.update(extra)
    return Order(**base)


def test_fmt_order_nunca_muestra_motivos_internos():
    order = _order(
        status="review",
        review_reason="Saldo del proveedor insuficiente (402 reseller_balance_insufficient).",
        failure_reason="HProxy: credenciales del proveedor rechazadas",
    )
    pantalla = fmt_order(order, product_name="Residencial Lite")
    _sin_prohibidas(pantalla, "fmt_order(review_reason/failure_reason)")
    assert "402" not in pantalla
    assert "reseller_balance" not in pantalla
    # En revisión el cliente recibe UNA línea amable de tienda oficial.
    assert "revisado por el equipo" in pantalla


def test_fmt_order_sin_motivos_no_anade_linea_de_revision():
    order = _order(status="awaiting_payment")
    pantalla = fmt_order(order, product_name="Residencial Lite")
    assert "revisado por el equipo" not in pantalla


# ============================================================ cotización


def _quote(notas: list[str]) -> Quote:
    return Quote(
        product_id=1, provider_product_id="residential-lite", quantity=5,
        unit_label="GB", shape="per_gb", country=None,
        unit_price_cents=40, subtotal_cents=200, fee_estimate_cents=0,
        total_cents=200, cost_total_cents=100, markup_percent=100, notes=notas,
    )


def test_fmt_quote_traduce_la_nota_interna():
    pantalla = fmt_quote(_quote(["precio_ajustado_al_suelo"]), "Residencial Lite")
    assert "Precio promocional aplicado" in pantalla
    assert "precio_ajustado_al_suelo" not in pantalla


def test_fmt_quote_descarta_notas_internas_sin_traduccion():
    pantalla = fmt_quote(_quote(["codigo_interno_desconocido"]), "Residencial Lite")
    assert "codigo_interno_desconocido" not in pantalla


# ============================================================ entrega


def test_fmt_delivery_sin_identificadores_del_upstream():
    order = _order(status="completed")
    pantalla = fmt_delivery(order, {
        "kind": "plan", "plan_id": "pl_upstream_9f2c", "gb_left": 3.2,
    })
    assert "pl_upstream" not in pantalla
    assert "GB restantes: 3.2" in pantalla


def test_fmt_delivery_formato_inesperado_nunca_viaja_crudo():
    order = _order(status="completed")
    pantalla = fmt_delivery(order, {"kind": "raro", "upstream_id": "xyz"})
    assert "<pre>" not in pantalla
    assert "xyz" not in pantalla
    assert "revisión manual" in pantalla


def test_fmt_delivery_proxies_seguiran_en_code_copiables():
    order = _order(status="completed")
    pantalla = fmt_delivery(order, {
        "kind": "proxies",
        "proxies": [{"host": "1.2.3.4", "port": 8000, "user": "u1", "pass": "p1"}],
    })
    assert "<code>1.2.3.4:8000:u1:p1</code>" in pantalla


# ============================================================ alertas del notificador


MODULOS_ALERTA = (
    "app/services/payments.py",
    "app/services/orders.py",
    "app/services/scheduler.py",
    "app/bot/error_handling.py",
    "app/bot/handlers/purchase.py",
    "app/bot/handlers/products.py",
)


def _literales_de_notificador(ruta: pathlib.Path) -> list[str]:
    """Extrae las cadenas (constantes y partes literales de f-strings) de
    TODAS las llamadas notifier.admin_alert(...) y notifier.user_message(...)
    del módulo, más los admin_detail de _abort_order_after_invoice_failure
    (viajan dentro de la alerta al titular). Barrido AST."""
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    llamadas: list[str] = []
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, ast.Call):
            continue
        func = nodo.func
        es_alerta = (
            isinstance(func, ast.Attribute)
            and func.attr in {"admin_alert", "user_message"}
        ) or (isinstance(func, ast.Name) and func.id == "_abort_order_after_invoice_failure")
        if not es_alerta:
            continue
        trozos: list[str] = []
        for argumento in nodo.args + list(nodo.keywords):
            for sub in ast.walk(argumento):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    trozos.append(sub.value)
        if trozos:
            llamadas.append("".join(trozos))
    return llamadas


@pytest.mark.parametrize("modulo", MODULOS_ALERTA)
def test_alertas_del_notificador_hablan_como_tienda_oficial(modulo: str):
    ruta = PROYECTO / modulo
    literales = _literales_de_notificador(ruta)
    assert literales, f"{modulo} debería tener llamadas al notificador"
    for literal in literales:
        # Los nombres de variables de configuración (NOWPAYMENTS_SANDBOX, etc.)
        # son referencias técnicas para el titular: se permiten solo como token.
        limpio = re.sub(r"\b[A-Z]+(?:_[A-Z0-9]+)+\b", "", literal)
        _sin_prohibidas(limpio, f"{modulo} · notificador")


def test_la_alerta_de_venta_pausada_conserva_los_numeros():
    """La alerta de capacidad insuficiente mantiene el dato operativo
    (requerido / disponible / reservado) con la redacción de tienda oficial."""
    ruta = PROYECTO / "app/services/payments.py"
    literales = _literales_de_notificador(ruta)
    alerta = "".join(l for l in literales if "VENTA EN PAUSA" in l)
    assert alerta, literales
    assert "requerido" in alerta
    assert "disponible" in alerta
    assert "reservado" in alerta
    assert "panel de aprovisionamiento" in alerta
