"""Regresiones v1.6.4 — precio de venta directo y precio rotativo.

Lo pedido: que el panel me diga el precio que ME CUESTA (como me lo da el
proveedor) y pueda modificar a CUÁNTO LO VENDO; que la ficha del cliente
muestre el precio por GB junto al mínimo y al máximo; precio ROTATIVO
(cambiarlo en el panel se refleja al instante, nunca un valor estático);
y fuera funciones innecesarias (el «recargo %» por producto — código
muerto que nunca afectó a los precios — y las reglas por categoría).
"""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import Product
from tests.conftest import seed_catalog
from tests.integration.tg_client import make_client

ADMIN_TG = 999  # ADMIN_IDS del fixture del entorno


async def _open_product_card(client) -> None:
    """Abre la ficha de Residencial Lite desde el menú del cliente."""
    await client.press("Comprar proxies")
    await client.press("Residencial")
    await client.press("Residencial Lite")


async def _reopen_product_card(client) -> None:
    """Reabre la ficha: vuelve a Categorías y re-renderiza (sin caché)."""
    await client.press("‹ Categorías")
    await client.press("Residencial")
    await client.press("Residencial Lite")


async def _set_override(env, cents: int | None) -> None:
    """Fija (o limpia) el precio directo de Residencial Lite."""
    async with env.sm() as session:
        product = (
            await session.execute(
                select(Product).where(Product.provider_product_id == "residential-lite")
            )
        ).scalar_one()
        product.price_override_cents = cents
        await session.commit()


async def test_ficha_del_cliente_muestra_precio_por_gb_rotativo(env, monkeypatch):
    """El cliente ve el precio por GB junto al mínimo y al máximo, y el
    valor sigue al panel AL INSTANTE (recalculado en cada render)."""
    await seed_catalog(env)
    client = await make_client(env, monkeypatch, 901)
    await client.start()

    await _open_product_card(client)
    # Automático: costo $0.40 + recargo global 100% = $0.80/GB.
    assert "Precio: $0.80/GB" in client.text()
    assert "Cantidad mínima:" in client.text()
    assert "Cantidad máxima:" in client.text()

    # El dueño fija $1.25/GB → la ficha lo refleja al instante.
    await _set_override(env, 125)
    await _reopen_product_card(client)
    assert "Precio: $1.25/GB" in client.text()

    # «quitar» (NULL) → vuelve al automático, también al instante.
    await _set_override(env, None)
    await _reopen_product_card(client)
    assert "Precio: $0.80/GB" in client.text()


async def test_precio_directo_es_exacto_en_la_cotizacion(env, monkeypatch):
    """El precio directo es lo que el cliente paga: cantidad × precio, sin
    recargos, comisiones ni suelo."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Productos y precios")
    await admin.press("Residencial Lite")      # ficha (v1.8.0)
    await admin.press("Cambiar precio")         # editor por botones
    await admin.press_step("$0.10", "➕")  # automático $0.80 → $0.90 directo

    client = await make_client(env, monkeypatch, 902)
    await client.start()
    await _open_product_card(client)
    assert "Precio: $0.90/GB" in client.text()
    await client.press("Elegir cantidad")
    await client.press("5 GB")  # v1.6.11: paquetes por botones (sin teclear)
    await client.press("Cotizar")
    assert "Total: $4.50 USD" in client.text()


async def test_precio_por_debajo_del_costo_se_marca_y_sigue_siendo_exacto(env, monkeypatch):
    """Vender por debajo del costo es decisión explícita del dueño: el
    Catálogo lo marca con ⚠️ y la cotización respeta el precio exacto (no lo
    bloquea el umbral de beneficio)."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Productos y precios")
    await admin.press("Residencial Lite")      # ficha (v1.8.0)
    await admin.press("Cambiar precio")         # editor por botones
    await admin.press_step("$0.50", "➖")   # $0.80 → $0.30
    await admin.press_step("$0.10", "➖")   # → $0.20
    await admin.press_step("$0.10", "➖")   # → $0.10

    # La FICHA marca la venta por debajo del costo (v1.8.0).
    await admin.press("‹ Volver al producto")
    assert "Vas PERDIENDO" in admin.text()
    await admin.press("‹ Productos")
    await admin.press("‹ Panel")
    await admin.press("Productos y precios")
    # Y el cliente paga exactamente $0.10/GB.
    client = await make_client(env, monkeypatch, 903)
    await client.start()
    await _open_product_card(client)
    assert "Precio: $0.10/GB" in client.text()
    await client.press("Elegir cantidad")
    await client.press("Cotizar")  # el preset inicial ya es 1 GB
    assert "Total: $0.10 USD" in client.text()


async def test_panel_sin_funciones_muertas(env, monkeypatch):
    """v1.6.4: fuera lo innecesario — ni «recargo %» por producto ni reglas
    por categoría; el control es UN recargo global + precio directo."""
    await seed_catalog(env)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")

    await admin.press("Productos y precios")
    await admin.press("Precio automático")
    assert not admin.has_button("Regla por categoría")
    assert "Reglas adicionales" not in admin.text()

    await admin.press("‹ Productos")
    assert not admin.has_button("Recargo")
    assert admin.has_button("Precio")
    # v1.8.0: la lista muestra el precio de venta en el botón del producto
    # (sin el precio público ajeno); el costo vive en la ficha.
    assert admin.has_button("$0.80/GB")
    assert "público" not in admin.text()
    await admin.press("Residencial Lite")
    assert "Tu costo: $0.40/GB" in admin.text()
    assert "Ganancia por unidad: $0.40" in admin.text()
