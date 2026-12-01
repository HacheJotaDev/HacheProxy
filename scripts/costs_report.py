#!/usr/bin/env python
"""Informe de costos comerciales — DIAGNÓSTICO LOCAL DE SOLO LECTURA (v1.4.0).

Corre EN LA VPS (dentro del contenedor o con el venv del proyecto) y produce
el informe completo de costos contra el proveedor REAL, sin exponer secretos,
sin crear pedidos y sin escribir en la base de datos:

  - Producto, identificador, unidad, cantidades mín/máx/permitidas.
  - Costo de revendedor verificado (yourCostCents vía GET /products/{id}/price,
    la cantidad mínima; productos por dirección: USA/30 días).
  - Precio público del proveedor (listCents).
  - Disponibilidad y estado (active/parked/retired; botShelf).
  - Variaciones por país y periodo (GET /products/{id}/price-list) en los
    productos vendidos por dirección.
  - `partner` del price-list: descuento, markup y si está en tu catálogo.

Nada se estima: lo no verificado se muestra como «pendiente». Las API keys se
leen del .env del proyecto y NUNCA se imprimen.

Uso:
    python scripts/costs_report.py            # tabla de costos (solo lectura)
    python scripts/costs_report.py --coins    # monedas de NOWPayments (diagnóstico)
    python scripts/costs_report.py --json     # salida JSON para procesar
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

# Raíz del proyecto al sys.path (el script vive en <raíz>/scripts/).
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("APP_ENV", "production")


async def costs_report(as_json: bool) -> int:
    from app.config import get_settings
    from app.integrations.hproxy import HProxyClient, HProxyError
    from app.money import fmt_usd

    settings = get_settings()
    if not settings.hproxy_api_key:
        print("ERROR: falta HPROXY_API_KEY en el .env (no se imprime su valor).", file=sys.stderr)
        return 2
    client = HProxyClient(settings.hproxy_api_key, settings.hproxy_api_base_url)
    rows: list[dict] = []
    try:
        products = await client.list_products()
        for p in products:
            row: dict = {
                "producto": p.name or p.provider_product_id,
                "id": p.product_id,
                "unidad": p.unit,
                "forma": p.shape,
                "estado": p.state or "active",
                "disponible": bool(p.available and p.bot_shelf and p.state in (None, "active")),
                "min": p.min_quantity,
                "max": p.max_quantity,
                "cantidades_permitidas": p.allowed_quantities,
                "costo_revendedor": None,
                "costo_moneda": "USD",
                "precio_publico": None,
                "error": None,
            }
            try:
                quote = await client.quote_price(
                    p.product_id,
                    max(1, p.min_quantity),
                    country="USA" if p.shape == "per_ip" else None,
                    period_days=30 if p.shape == "per_ip" else None,
                )
                qty = max(1, int(quote.quantity or p.min_quantity or 1))
                unit = int(quote.total_cents) // qty
                row["costo_revendedor"] = unit if unit > 0 else None
                row["precio_publico"] = quote.list_cents
            except HProxyError as exc:
                row["error"] = f"{exc}"[:160]
            # Variaciones país/periodo (solo productos por dirección).
            if p.shape == "per_ip":
                try:
                    listing = await client.price_list(p.product_id, country="USA")
                    row["variaciones_usa"] = [
                        {
                            "periodo_dias": ln.period_days,
                            "costo": ln.your_cost_cents,
                            "publico": ln.list_cents,
                            "disponible": ln.available,
                        }
                        for ln in listing.lines
                    ]
                    row["partner"] = listing.partner
                except HProxyError:
                    pass  # per-GB/tier responden 400 no_price_list: sin variaciones
            rows.append(row)
    finally:
        await client.aclose()

    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    print("=" * 78)
    print("INFORME DE COSTOS COMERCIALES — HProxy (solo lectura, nada se estima)")
    print("=" * 78)
    pendientes = 0
    for r in rows:
        costo = (
            f"{fmt_usd(r['costo_revendedor'])}/{r['unidad']}" if r["costo_revendedor"] else "PENDIENTE DE VERIFICAR"
        )
        publico = f"{fmt_usd(r['precio_publico'])}/{r['unidad']}" if r["precio_publico"] else "—"
        estado = r["estado"] + ("" if r["disponible"] else " (NO vendible aquí)")
        print(f"\n📦 {r['producto']}  [{r['id']}]")
        print(f"   Unidad {r['unidad']} · Estado {estado} · Min {r['min']}"
              + (f" · Máx {r['max']}" if r["max"] else ""))
        if r["cantidades_permitidas"]:
            print(f"   Cantidades permitidas: {r['cantidades_permitidas']}")
        print(f"   Costo revendedor (yourCostCents): {costo}")
        print(f"   Precio público del proveedor (listCents): {publico}")
        if r.get("variaciones_usa"):
            print("   Variaciones USA (price-list):")
            for v in r["variaciones_usa"]:
                disp = "disponible" if v["disponible"] else "AGOTADO"
                costo_v = fmt_usd(v["costo"]) if v["costo"] is not None else "?"
                publico_v = fmt_usd(v["publico"]) if v["publico"] is not None else "?"
                print(f"     · {v['periodo_dias']}d: costo {costo_v} · público {publico_v} · {disp}")
        if r.get("partner"):
            print(f"   Partner: {r['partner']}")
        if r["error"]:
            pendientes += 1
            print(f"   ⚠️ Error de verificación: {r['error']}")
            if "no_price_list" in r["error"]:
                print("     (producto de precio por unidad: cotízalo en el bot)")
    print("\n" + "=" * 78)
    print(f"Total productos remotos: {len(rows)} · con error de verificación: {pendientes}")
    print("Consulta de SOLO LECTURA: no se creó ningún pedido ni factura.")
    return 0


async def coins_report(as_json: bool) -> int:
    from app.config import get_settings
    from app.integrations.nowpayments import NowPaymentsClient
    from app.integrations.nowpayments.schemas import NpError

    settings = get_settings()
    if not settings.nowpayments_api_key:
        print("ERROR: falta NOWPAYMENTS_API_KEY en el .env (no se imprime su valor).", file=sys.stderr)
        return 2
    client = NowPaymentsClient(settings.nowpayments_api_key, settings.nowpayments_base_url)
    try:
        try:
            merchant = await client.get_merchant_currencies()
            m = {"status": "ok", "cantidad": len(merchant.currencies), "monedas": merchant.currencies}
        except NpError as exc:
            m = {"status": f"error (HTTP {exc.status_code})" if exc.status_code else "error de red",
                 "cantidad": 0, "monedas": [], "detalle": str(exc)[:160]}
        try:
            public = await client.get_currencies()
            pub = {"status": "ok", "cantidad": len(public.currencies), "muestra": public.currencies[:10]}
        except NpError as exc:
            pub = {"status": "error", "cantidad": 0, "muestra": [],
                   "detalle": str(exc)[:160]}
    finally:
        await client.aclose()

    if as_json:
        print(json.dumps({"merchant": m, "public": pub}, ensure_ascii=False, indent=2))
    else:
        print("=" * 78)
        print("MONEDAS DE NOWPAYMENTS — diagnóstico de solo lectura")
        print("=" * 78)
        print(f"\nEntorno: {settings.nowpayments_base_url}"
              f" ({'sandbox' if settings.nowpayments_sandbox else 'producción'})")
        print(f"Monedas del comercio (GET /merchant/coins): {m['status']} · {m['cantidad']}")
        if m["monedas"]:
            print("  " + ", ".join(m["monedas"]))
        print(f"Monedas generales (GET /currencies, público): {pub['status']} · {pub['cantidad']}")
        if pub.get("muestra"):
            print("  muestra: " + ", ".join(pub["muestra"]))
        print()
        if m["status"] == "ok" and m["cantidad"] == 0:
            print("CONCLUSIÓN: la API responde, pero tu comercio no tiene monedas")
            print("habilitadas. Actívalas en el panel de NOWPayments con la cuenta del")
            print("titular: Account → Coin settings (Coins). Este script no cambia nada")
            print("en la cuenta (compartida con otros proyectos).")
        elif m["status"] != "ok":
            print(f"CONCLUSIÓN: la consulta del comercio falló ({m.get('detalle', '')}).")
            print("Revisa la clave API y su entorno (sandbox/producción).")
        else:
            print("CONCLUSIÓN: el comercio tiene monedas habilitadas.")
        print("\nConsulta de SOLO LECTURA: nada se creó ni modificó en la cuenta.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Informe de costos / monedas (solo lectura)")
    parser.add_argument("--coins", action="store_true", help="diagnóstico de monedas de NOWPayments")
    parser.add_argument("--json", action="store_true", help="salida JSON")
    args = parser.parse_args()
    try:
        if args.coins:
            return asyncio.run(coins_report(args.json))
        return asyncio.run(costs_report(args.json))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
