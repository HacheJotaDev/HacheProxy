"""Utilidades monetarias: TODO se opera en céntimos enteros (int).

Nunca float para dinero. Las conversiones Decimal→céntimos usan ROUND_HALF_UP
a nivel de céntimo. Formato de visualización: USD.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, ROUND_CEILING, Decimal, InvalidOperation

CENT = Decimal("0.01")


def decimal_to_cents(value: Decimal | str | int) -> int:
    """Convierte un valor USD (Decimal/str/int ya en céntimos) a céntimos enteros HALF_UP."""
    if isinstance(value, int):
        return value
    d = value if isinstance(value, Decimal) else Decimal(str(value))
    return int((d * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def apply_markup(cost_cents: int, markup_percent: Decimal | int | str) -> int:
    """Precio de venta = costo × (1 + recargo/100), redondeado al céntimo (HALF_UP).

    Ejemplos con 100%: 50→100, 125→250, 300→600, 1000→2000.
    """
    cost = Decimal(cost_cents) / Decimal(100)
    mp = markup_percent if isinstance(markup_percent, Decimal) else Decimal(str(markup_percent))
    price = cost * (Decimal(1) + mp / Decimal(100))
    return int((price * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def price_with_fees(base_cents: int, fee_percent: Decimal | int | str) -> int:
    """Eleva el precio para absorber una comisión % sobre el precio de venta.

    precio_final = base / (1 - fee/100), redondeado HACIA ARRIBA al céntimo
    para no quedar por debajo del objetivo de beneficio.
    """
    fp = fee_percent if isinstance(fee_percent, Decimal) else Decimal(str(fee_percent))
    if fp <= 0:
        return base_cents
    if fp >= 100:
        raise ValueError("fee_percent debe ser < 100")
    base = Decimal(base_cents) / Decimal(100)
    price = base / (Decimal(1) - fp / Decimal(100))
    return int((price * 100).quantize(Decimal("1"), rounding=ROUND_CEILING))


def cents_to_decimal(cents: int) -> Decimal:
    return Decimal(cents) / Decimal(100)


# v1.4.0 (BUG-05): redes embebidas en los identificares oficiales de
# NOWPayments (verificado en vivo contra GET /v1/currencies: usdtbsc,
# usdterc20, usdtton, usdtmatic, usdtarb, usdtsol, ethbsc, bnbbsc…):
# moneda y red viajan en UN solo identificador oficial.
NETWORK_SUFFIXES = {
    "erc20": "Ethereum (ERC20)",
    "trc20": "TRON (TRC20)",
    "bsc": "BSC (BEP20)",
    "ton": "TON",
    "sol": "Solana",
    "matic": "Polygon",
    "arb": "Arbitrum",
    "base": "Base",
    # v1.4.1: redes de la respuesta REAL autenticada de /merchant/coins
    # (USDCARC20, USDTARC20, USDTOPBNB…). ARC20 y opBNB son los sufijos de red
    # de esos identificadores oficiales.
    "arc20": "ARC20",
    "opbnb": "opBNB",
    "lna": "Lightning",
    "mainnet": "Ethereum (mainnet)",
    "erc20l2": "Ethereum L2",
}


def currency_label(identifier: str) -> str:
    """Identificador oficial de NOWPayments → etiqueta legible con RED.

    «usdtbsc» → «USDT (BSC (BEP20))»; «btc» → «BTC». El identificador que viaja
    a la API NUNCA se transforma: la etiqueta es solo para mostrar.
    """
    ident = (identifier or "").strip().lower()
    if not ident:
        return ""
    for suffix, network in sorted(NETWORK_SUFFIXES.items(), key=lambda kv: -len(kv[0])):
        if ident.endswith(suffix) and len(ident) > len(suffix):
            base = ident[: -len(suffix)].upper()
            return f"{base} ({network})"
    return ident.upper()


def fmt_usd(cents: int) -> str:
    """$1,234.56 — para mostrar en Telegram e informes."""
    return f"${cents_to_decimal(cents):,.2f}"


def parse_usd_amount(text: str) -> int | None:
    """Parsea entrada de admin ('12.5', '12,50', '$12.50') a céntimos. None si inválido."""
    t = (text or "").strip().lstrip("$").replace(",", ".")
    try:
        d = Decimal(t)
    except (InvalidOperation, ValueError):
        return None
    if d < 0 or d > Decimal("1000000"):
        return None
    return int((d * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def parse_percent(text: str) -> Decimal | None:
    """Parsea porcentaje ('100', '12.5') como Decimal >= 0 y < 10000."""
    t = (text or "").strip().rstrip("%").replace(",", ".")
    try:
        d = Decimal(t)
    except (InvalidOperation, ValueError):
        return None
    if d < 0 or d >= 10000:
        return None
    return d


def is_partial(expected_cents: int, received_cents: int | None) -> bool:
    """Un pago es parcial cuando se recibió algo pero menos de lo esperado."""
    if received_cents is None:
        return False
    return 0 < received_cents < expected_cents
