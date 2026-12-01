"""Regresiones v1.8.1 — «Sincronizar» ya no borra los precios + 2.ª tanda de
emojis premium del propietario.

- BUG-SYNC-1: sync_catalog machacaba cost_cents/cost_verified_at con lo que
  trae el listado (que en la API real NO publica coste: tri-state None).
  Pulsar «🔄 Sincronizar» dejaba la tienda entera «sin precio». Ahora el
  coste solo se toca si el listado lo trajo de verdad.
- BUG-SYNC-2: el conciliador llamaba verify_costs() SIN el proveedor
  (TypeError en cada re-verificación de 12 h; el ciclo entero abortaba con
  rollback y los costos nunca se refrescaban solos).
- BUG-SYNC-3: el botón «Sincronizar» ahora re-verifica costos al instante y
  muestra el resumen; los precios vuelven a verse sin esperar al conciliador.
- EMOJIS: la 2.ª tanda de IDs premium existe y en sus DOS variantes
  (con y sin selector U+FE0F): «⚡» y «⚡️» deben convertir igual.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.bot.emojis import EMOJIS, pe
from app.db.models import Product
from app.services.scheduler import Reconciler
from tests.conftest import seed_catalog
from tests.integration.tg_client import make_client

ADMIN_TG = 999


# ============================================================ BUG-SYNC-1


async def test_re_sincronizar_conserva_costos_verificados(env):
    """El listado remoto sin coste NO borra el coste ya verificado."""
    await seed_catalog(env)  # sync + verify (el price door del mock: $0.40)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        row = (
            await session.execute(
                select(Product).where(Product.provider_product_id == "residential-lite")
            )
        ).scalar_one()
        assert row.cost_cents == 40
        assert row.cost_verified_at is not None
        sellado = row.cost_verified_at

        # Re-sincronizar: el mock tampoco publica coste en /products…
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        row2 = await bundle.catalog.get_by_provider_id("residential-lite")
        # …y el coste verificado DEBE seguir intacto (antes: None = «sin precio»).
        assert row2.cost_cents == 40
        assert row2.cost_verified_at == sellado


async def test_sync_con_coste_en_el_listado_lo_actualiza(env):
    """Si el listado SÍ trae coste (objeto «price»), la sincronización lo usa."""
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        assert (await bundle.catalog.sync_catalog(env.hp))["ok"]
        await session.commit()
    # El price door sigue siendo la fuente de verdad cuando falta: verificado.
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        costs = await bundle.catalog.verify_costs(env.hp)
        assert costs["verified"] >= 1
        row = await bundle.catalog.get_by_provider_id("residential-lite")
        assert row.cost_cents == 40 and row.cost_verified_at is not None


# ============================================================ BUG-SYNC-2


async def test_conciliador_pasa_proveedor_a_verify_costs(env):
    """_maybe_verify_costs ya no lanza TypeError (llamaba sin proveedor)."""
    await seed_catalog(env)
    async with env.sm() as session:
        bundle = env.container.bundle(session)
        # Envejecer el sello (>12 h) para forzar la re-verificación.
        rows = (await session.execute(select(Product))).scalars().all()
        for row in rows:
            row.cost_verified_at = datetime.now(timezone.utc) - timedelta(hours=13)
        await session.commit()
        reconciler = Reconciler(env.container)
        report = await reconciler._maybe_verify_costs(bundle)  # antes: TypeError
        assert report.get("ok") is True
        assert report.get("verified", 0) >= 1


# ============================================================ BUG-SYNC-3


async def test_boton_sincronizar_reverifica_y_muestra_precios(env, monkeypatch):
    """Pulsar «🔄 Sincronizar» deja los precios visibles y muestra el resumen."""
    await seed_catalog(env, enabled=True)
    admin = await make_client(env, monkeypatch, ADMIN_TG)
    await admin.start()
    await admin.send("/admin")
    await admin.press("Productos y precios")

    def botones_con(fragmento: str) -> list[str]:
        return [b.get("text") or "" for b in admin.buttons() if fragmento in (b.get("text") or "")]

    # Estado inicial correcto: precio automático en el BOTÓN (0.40 + 100 %).
    assert any("$0.80/GB" in t for t in botones_con("Residencial Lite")), admin.buttons()

    await admin.press("Sincronizar")

    # Resumen REAL en pantalla…
    assert "Sincronizado ahora" in admin.text()
    assert "costos verificados" in admin.text()
    # …y los precios SIGUEN visibles en los botones (antes: toda la lista
    # «sin precio» porque sync_catalog borraba el coste verificado).
    assert any("$0.80/GB" in t for t in botones_con("Residencial Lite")), admin.buttons()
    assert not botones_con("sin precio"), admin.buttons()


# ============================================================ emojis 2.ª tanda


def test_segunda_tanda_de_emojis_premium_con_variantes():
    """Los IDs nuevos existen, con la variante correcta en cada dirección."""
    pares = {
        "⚠️": "5881702736843511327",
        "⚡️": "5843553939672274145",
        "⛔️": "5275969776668134187",
        "✅": "5985596818912712352",
        "✏️": "5879841310902324730",
        "➕": "5775937998948404844",
        "➖": "5276201700607140636",
        "⏪": "5190811213822471950",
        "🗺️": "5190525817540618211",
        "🌐": "5879585266426973039",
        "👆": "5229077409629752304",
        "👥": "5258513401784573443",
        "💱": "5296658449449361176",
        "💰": "5897958754267174109",
        "📊": "5931472654660800739",
        "🔎": "5429571366384842791",
        "🔢": "5226513232549664618",
        "📅": "5967412305338568701",  # v1.8.2: ID corregido por el propietario
        "🚦": "5249174313227014606",
        "🚨": "5474562737948370911",
        "🚩": "5460755126761312667",
        "🚫": "5877413297170419326",
        "🛒": "5190413456901186980",
        "⛵": "5192691052288453511",
        "🛠": "5988023995125993550",
        "🤖": "5985780596268339498",
        "🏠": "5192818337939238559",
        "💲": "5190865759907129881",
    }
    for emoji, eid in pares.items():
        assert EMOJIS.get(emoji) == eid, f"ID incorrecto para {emoji!r}"
        if "\ufe0f" in emoji:
            assert EMOJIS.get(emoji.replace("\ufe0f", "")) == eid, (
                f"falta variante sin FE0F de {emoji!r}"
            )
        else:
            assert EMOJIS.get(emoji + "\ufe0f") == eid, (
                f"falta variante con FE0F de {emoji!r}"
            )


def test_pe_convierte_en_ambas_variantes_fe0f():
    """«⚡» (sin selector) y «⚡️» (con selector) convierten AL GOBIERNO ID."""
    eid = "5843553939672274145"
    assert f'emoji-id="{eid}"' in pe("⚡ Proxies")
    assert f'emoji-id="{eid}"' in pe("⚡️ Proxies")
    assert "<tg-emoji" not in pe("✓ sin ID")
