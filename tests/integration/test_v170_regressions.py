"""Regresiones v1.7.0 en el dispatcher REAL — /updateBot y paginación.

- /updateBot (solo admins): pantalla de búsqueda con GitHub simulado,
  actualización disponible → confirmación → cancelar; sin novedad → «al día».
- El dashboard muestra la versión instalada y el botón «♻️ Actualizar bot».
- Los clientes NO acceden a /updateBot ni a la sección «update».
- «Mis pedidos» paginado: 11 pedidos → página 1 (10) + «Ver más» (el 11º).
"""

from __future__ import annotations

import httpx

from sqlalchemy import select

from app.db.models import Order
from app.services import updater
from tests.conftest import make_paid_order, make_user, seed_catalog
from tests.integration.tg_client import make_client

ADMIN_TG = 999  # ADMIN_IDS del fixture del entorno


def _patch_github(monkeypatch, version: str) -> None:
    """fetch_remote contra un GitHub simulado (solo lectura)."""
    import app.services.updater as upd

    def handler(request: httpx.Request) -> httpx.Response:
        if "raw.githubusercontent.com" in str(request.url):
            return httpx.Response(200, text=f"{version}\n")
        return httpx.Response(200, json={
            "sha": "cafe1234567890",
            "commit": {"message": f"v{version}: novedad simulada"},
        })

    original = httpx.AsyncClient
    monkeypatch.setattr(
        upd.httpx, "AsyncClient",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )


async def test_updatebot_busca_y_ofrece_instalacion(env, monkeypatch):
    await seed_catalog(env)
    _patch_github(monkeypatch, "9.9.9")
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/updatebot")

    assert "Actualizar bot" in admin.text()
    assert f"Versión instalada: v{updater.local_version()}" in admin.text()
    assert "Versión en GitHub: v9.9.9" in admin.text()
    assert "Hay una actualización disponible" in admin.text()
    assert admin.has_button("⬇️ Instalar v9.9.9")

    # Confirmación antes de instalar (acción con reinicio)
    await admin.press("Instalar")
    assert "Se instalará" in admin.text()
    assert "Se instalan dependencias" in admin.text()
    assert admin.has_button("✅ Sí, instalar ahora")

    # Cancelar vuelve a la pantalla de actualización (NADA se instala)
    await admin.press("Cancelar")
    assert "Actualizar bot" in admin.text()
    assert not admin.has_button("✅ Sí, instalar ahora")


async def test_updatebot_al_dia_y_boton_en_el_dashboard(env, monkeypatch):
    await seed_catalog(env)
    _patch_github(monkeypatch, updater.local_version())
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")

    # v1.7.0: versión visible + botón de actualización en el dashboard
    assert f"Versión instalada: v{updater.local_version()}" in admin.text()
    assert admin.has_button("Actualizar bot")
    await admin.press("Actualizar bot")
    assert "Estás en la última versión publicada" in admin.text()
    assert not admin.has_button("Instalar")
    assert admin.has_button("Reiniciar bot")

    # La confirmación de reinicio se puede cancelar sin reiniciar
    await admin.press("Reiniciar bot")
    assert admin.has_button("🛑 Sí, reiniciar ahora")
    await admin.press("Cancelar")
    assert "Actualizar bot" in admin.text()


async def test_cliente_no_puede_actualizar(env, monkeypatch):
    """/updateBot y la sección «update» son exclusivos de admins."""
    await seed_catalog(env)
    await make_user(env, ADMIN_TG)
    client = await make_client(env, monkeypatch, 111)
    await client.start()

    before = client.text()
    await client.send("/updatebot")
    assert client.text() == before
    await client.press_data("adm:update:check")
    await client.press_data("adm:update:go")
    await client.press_data("adm:update:restart_go")
    assert client.text() == before


async def test_mis_pedidos_paginado(env, monkeypatch):
    """BUG-H: con 11 pedidos, la página 1 muestra 10 y «Ver más» abre el
    resto (el pedido más antiguo vive en la página 2)."""
    await seed_catalog(env)
    user = await make_user(env, 901)
    numbers = []
    for _ in range(11):
        _invoice, _outcome = await make_paid_order(env, user, quantity=1, enable_live=True)
        async with env.sm() as session:
            number = (
                await session.execute(select(Order.number).order_by(Order.id.desc()).limit(1))
            ).scalar_one()
        numbers.append(number)

    # numbers se captura por iteración con MAX(id): numbers[0] es el más
    # ANTIGUO y numbers[-1] el más reciente.
    oldest, newest = numbers[0], numbers[-1]
    client = await make_client(env, monkeypatch, 901)
    await client.start()
    await client.press("Mis pedidos")

    assert client.has_button("⬇️ Ver más")
    assert client.has_button(f"Ver estado · {newest}")    # el más nuevo (pág. 1)
    assert not client.has_button(f"Ver estado · {oldest}")  # el más antiguo (pág. 2)

    await client.press("Ver más")
    assert client.has_button(f"Ver estado · {oldest}")
    assert not client.has_button(f"Ver estado · {newest}")
