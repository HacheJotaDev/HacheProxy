"""Regresiones v1.8.2 — «2 Mobile Proxies» fusionados + iconos premium en vivo.

- BUG-SYNC-4: dos filas del catálogo con el MISMO nombre visible (el caso del
  panel: «⛔ Mobile Proxies · pausado» + «✅ Mobile Proxies · $3.00/GB») se
  fusionan en la sincronización: se conserva la mejor fila y la otra queda
  retirada con `meta.duplicado_de`. Mismo nombre en unidad distinta NO se toca.
- ICONOS: tras pulsar los botones reales del panel, las etiquetas llevan el
  texto limpio y el markup serializado contiene `icon_custom_emoji_id`.
"""

from __future__ import annotations

from sqlalchemy import select

from app.bot.emojis import EMOJIS
from app.db.models import Product
from app.integrations.hproxy.schemas import ProviderProduct
from tests.conftest import seed_catalog
from tests.integration.tg_client import make_client

ADMIN_TG = 999


def _duo_mobile() -> list[ProviderProduct]:
    """El escenario real del proveedor: DOS productos llamados «Mobile Proxies»."""
    return [
        ProviderProduct(
            product_id="mobile-rotating",
            name="Mobile Proxies",
            family="mobile",
            description="Móviles rotativos por GB",
            shape="gateway_gb",
            unit="GB",
            state="active",
            available=True,
            bot_shelf=True,
            min_quantity=1,
            max_quantity=100,
        ),
        ProviderProduct(
            product_id="mobile-legacy",
            name="Mobile Proxies",
            family="mobile",
            description="Duplicado del proveedor (mismo nombre visible)",
            shape="gateway_gb",
            unit="GB",
            state="active",
            available=True,
            bot_shelf=True,
            min_quantity=1,
            max_quantity=100,
        ),
    ]


def _patch_duo(env, monkeypatch) -> None:
    """Parchea list_products del cliente mock con el dúo duplicado.

    Se captura el método original ANTES de parchear (atributo de instancia):
    así el parche no puede recurrirse a sí mismo.
    """
    original = env.hp.list_products

    async def solo_duo():
        return _duo_mobile()

    monkeypatch.setattr(env.hp, "list_products", solo_duo, raising=True)
    assert original is not None  # capturado para claridad; no se usa


async def _vivos_de(session, nombre: str) -> list[Product]:
    return list(
        (
            await session.execute(
                select(Product).where(Product.name == nombre, Product.state != "retired")
            )
        )
        .scalars()
    )


# ============================================================ BUG-SYNC-4


async def test_sync_fusiona_duplicados_con_el_mismo_nombre(env, monkeypatch):
    """Dos «Mobile Proxies» → una fila viva y la otra retirada con motivo."""
    _patch_duo(env, monkeypatch)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.catalog.sync_catalog(env.hp)
        assert result["ok"]
        assert result["fusionados"] == 1
        assert result["duplicados"] == ["Mobile Proxies"]
        await session.commit()

    async with env.sm() as session:
        filas = (
            (await session.execute(select(Product).order_by(Product.id))).scalars().all()
        )
        vivos = [p for p in filas if p.state != "retired"]
        retirados = [p for p in filas if p.state == "retired"]
        assert len(vivos) == 1 and len(retirados) == 1
        assert vivos[0].name == "Mobile Proxies"
        assert (vivos[0].meta or {}).get("duplicado_de") is None
        assert (retirados[0].meta or {}).get("duplicado_de") == vivos[0].provider_product_id


async def test_sync_conserva_la_fila_activa_con_precio(env, monkeypatch):
    """El caso EXACTO del panel: pausado+activo → se queda el ACTIVO con su precio."""
    _patch_duo(env, monkeypatch)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.catalog.sync_catalog(env.hp)
        assert result["ok"]
        await session.commit()

    # Recrear la escena del panel del propietario: la fila que quedó viva pasa
    # a «pausada» y la retirada se resucita como ACTIVA con su precio de venta
    # puesto a mano (ambos ids siguen existiendo en el proveedor).
    async with env.sm() as session:
        filas = (
            (
                await session.execute(
                    select(Product).where(Product.name == "Mobile Proxies").order_by(Product.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(filas) == 2
        viva, retirada = filas
        viva.enabled = False                     # «⛔ Mobile Proxies · pausado»
        retirada.state = "active"
        retirada.available = True
        retirada.enabled = True                  # «✅ Mobile Proxies · $3.00/GB»
        retirada.price_override_cents = 300
        await session.commit()

    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.catalog.sync_catalog(env.hp)
        assert result["fusionados"] == 1
        await session.commit()

    async with env.sm() as session:
        vivos = await _vivos_de(session, "Mobile Proxies")
        assert len(vivos) == 1
        quedado = vivos[0]
        assert quedado.enabled is True
        assert quedado.price_override_cents == 300
        assert (quedado.meta or {}).get("duplicado_de") is None


async def test_sync_no_confunde_mismo_nombre_en_unidad_distinta(env, monkeypatch):
    """«Mobile Proxies» por GB y por IP SON productos distintos: nada se fusiona."""
    async def duo_unidades():
        return [
            _duo_mobile()[0],
            ProviderProduct(
                product_id="mobile-per-ip",
                name="Mobile Proxies",
                family="mobile",
                description="Móviles dedicados por IP",
                shape="per_ip",
                unit="IP",
                state="active",
                available=True,
                bot_shelf=True,
                min_quantity=1,
                max_quantity=20,
            ),
        ]

    monkeypatch.setattr(env.hp, "list_products", duo_unidades, raising=True)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        result = await bundle.catalog.sync_catalog(env.hp)
        assert result["ok"]
        assert result["fusionados"] == 0
        await session.commit()
        vivos = list(
            (await session.execute(select(Product).where(Product.state != "retired"))).scalars()
        )
        assert len(vivos) == 2


# ============================================================ iconos en vivo


async def test_botones_del_panel_llevan_icono_premium(env, monkeypatch):
    """Etiquetas limpias + icon_custom_emoji_id en el markup serializado."""
    await seed_catalog(env, enabled=True)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Productos y precios")

    producto = admin.find_button("Residencial Lite")
    # etiqueta SIN el ✅ inicial (va como icono) y con el precio intacto
    assert not producto["text"].startswith("✅")
    assert "$0.80/GB" in producto["text"]
    assert producto["icon_custom_emoji_id"] == EMOJIS["✅"]

    # botones sin emoji del catálogo pasan intactos
    panel = admin.find_button("‹ Panel")
    assert panel["text"] == "‹ Panel"
    assert "icon_custom_emoji_id" not in panel

    # la bienvenida (/start) también lleva iconos en el menú
    await admin.start()
    comprar = admin.find_button("Comprar proxies")
    assert comprar["text"] == "Comprar proxies"
    assert comprar["icon_custom_emoji_id"] == EMOJIS["🛒"]


async def test_sincronizar_fusiona_en_cada_pase_mientras_dure_el_duplicado(env, monkeypatch):
    """Re-sincronizar con el dúo del proveedor sigue dejando UNA fila viva."""
    _patch_duo(env, monkeypatch)
    for _ in range(2):
        async with env.sm() as session:
            bundle = env.container.bundle(session)
            result = await bundle.catalog.sync_catalog(env.hp)
            assert result["ok"]
            assert result["fusionados"] == 1
            await session.commit()
        async with env.sm() as session:
            vivos = await _vivos_de(session, "Mobile Proxies")
            assert len(vivos) == 1
