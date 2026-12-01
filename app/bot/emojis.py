"""Emojis premium de Telegram (custom emoji) para toda la interfaz.

Los «emojis premium» son custom emoji del sistema de Telegram que se envían
como entidades `custom_emoji` (HTML: `<tg-emoji emoji-id="…">emoji</tg-emoji>`).
En chats con el bot activo se renderiza la variante premium; si el bot aún no
tiene nombres adicionales en Fragment, Telegram muestra el emoji normal de
dentro de la etiqueta (degradación elegante: nunca se rompe el mensaje).

Uso:
- `pe(texto)` convierte TODOS los emojis conocidos del texto en sus etiquetas
  `<tg-emoji>`; el resto del texto pasa intacto (las pantallas ya llevan su
  HTML propio: <b>, <i>, <code>, <pre>… y el contenido dinámico llega
  escapado con `esc()`, así que aquí NO se escapa nada). Desde v1.8.2 es
  IDEMPOTENTE: pasar dos veces un texto no anida etiquetas.
- `emoji_inicial()` + `emoji_de_id()` sirven a app/bot/icons.py para poner
  el icono premium del botón (Bot API 9.4 `icon_custom_emoji_id`).

Mantenimiento del catálogo (igual que el detector del propietario):
- El catálogo básico vive aquí mismo (EMOJIS_BASE).
- Si existe `emojis_premium.json` junto al proceso, se mezcla ENCIMA (útil
  para añadir más IDs con el detector sin tocar código). Claves duplicadas:
  la última gana (mismo comportamiento que json.load).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

# ------------------------------------------------------------------ catálogo
# IDs reales de Telegram guardados por el detector de emojis premium del
# propietario (mismo formato que emojis_premium.json). Duplicados de las
# listas originales (✉️, 💰, 🔒, ✅): se mantiene la ÚLTIMA aparición
# (igual que json.load) — para 💰 el ID nuevo de la segunda tanda.
EMOJIS_BASE: dict[str, str] = {
    "❌": "5258318620722733379",
    "👑": "5807868868886009920",
    "🔄": "5877410604225924969",
    "👤": "5258011929993026890",
    "💡": "5258216851472654189",
    "🚀": "5366357681240031250",
    "♾": "5271934788037517525",
    "💼": "5258260149037965799",
    "📂": "6017174676898321263",
    "💳": "5927169041595634481",
    "📌": "5258461531464539536",
    "🎉": "5994502837327892086",
    "➡️": "5174695057713792085",
    "🗃": "5967456680940671207",
    "🔑": "6005570495603282482",
    "🧭": "5866268458332720879",
    "👇": "5231102735817918643",
    "🖼": "5778670366947806278",
    "⛓": "5260730055880876557",
    "🥇": "5440539497383087970",
    "💾": "5884064642438795702",
    "❓": "5873121512445187130",
    "♻️": "5262934980421492594",
    "🛑": "5330512249259847609",
    "🏷": "5985433648810171091",
    "🔁": "6005843436479975944",
    "🆕": "5886306834410640699",
    "🖊": "5985774024968379294",
    "📢": "5771695636411847302",
    "📁": "5257965810634202885",
    "📄": "5956561916573782596",
    "⭐️": "5956148757899776734",
    "👋": "5994750571041525522",
    "🛡": "5994763481713217957",  # v1.8.3: ID nuevo del propietario (sustituye a 📦 en toda la UI)
    "📞": "5897488197650223178",
    "🧹": "6007942490076745785",
    "⬇️": "5470112026548257635",
    "🪪": "5936017305585586269",
    "💬": "5287595522993991899",
    "🎯": "5310278924616356636",
    "☄️": "5364288198493096346",
    "⚙": "5258096772776991776",
    "☝️": "5301096984617166561",
    "📍": "5778661935927004845",
    "📎": "5877495434124988415",
    "🪙": "5258368777350816286",
    "🧮": "5303214794336125778",
    "🧩": "5472262490903554982",
    "🛜": "5924681813149618024",
    "📈": "5258391025281408576",
    "📉": "5246762912428603768",
    "✂️": "5237808360882977239",
    "🗑": "5985493993100679671",
    "🔧": "5264908182886557148",
    "🆓": "5406756500108501710",
    "🏳️": "5994378304751145264",
    "✉️": "5985817223749439505",
    "🔒": "5832546462478635761",
    "1️⃣": "5418150395509751203",
    "2️⃣": "5416066838154988064",
    "3️⃣": "5415583675809022417",
    "4️⃣": "5415809105757486109",
    # ── 2.ª tanda del propietario (v1.8.1): símbolos y pictogramas del panel.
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
    # ── 3.ª tanda del propietario (v1.8.2): símbolos restantes de la UI.
    # ⏪, ✅, 📄, 🗃 y 🔎 reconfirmados con el mismo ID; 📅 llega con el ID
    # CORREGIDO (el de la 2.ª tanda era erróneo).
    "🕔": "5258419835922030550",
    "ℹ️": "5258503720928288433",
    "⌛": "5386367538735104399",
    "⌨": "5877396173135811032",
    "⏸": "5359543311897998264",
    "🌎": "5224450179368767019",
    "💵": "5967390100357648692",
    "🛟": "5195429725299822972",
    "🧱": "5436275698664759373",
    "🧾": "5444856076954520455",
}

# Gemelos visuales (v1.8.2): glyphs que el bot ya usaba y para los que la
# lista del propietario trae el ID del par casi idéntico. El usuario premium
# ve el custom emoji del ID; sin premium se ve el glyph original del texto.
EMOJIS_ALIAS: dict[str, str] = {
    "🔍": "5429571366384842791",   # lupa ← ID de 🔎
    "🌍": "5224450179368767019",   # globo ← ID de 🌎
    "🗓️": "5967412305338568701",   # calendario espiral ← ID de 📅
    "🔐": "5832546462478635761",   # candado con llave ← ID de 🔒
    "📋": "5956561916573782596",   # portapapeles ← ID de 📄
}

# Archivo opcional (mismo formato que el detector del propietario:
# {"✅": "5258...", ...}); se mezcla encima del catálogo base.
EMOJIS_FILE = Path("emojis_premium.json")


def _load_emojis() -> dict[str, str]:
    emojis = dict(EMOJIS_BASE)
    # Alias de gemelos: el ID del par casi idéntico (la última clave gana,
    # mismo comportamiento que json.load).
    emojis.update(EMOJIS_ALIAS)
    # Variantes con selector de variación (U+FE0F), en AMBAS direcciones
    # (v1.8.1): los clientes escriben «⚙️» aunque la clave sea «⚙» y al
    # revés («⚡» sin FE0F contra la clave «⚡️»). Registrar las dos formas
    # de CADA clave evita el emoji normal colgado tras la etiqueta premium.
    # v1.8.2: el bucle recorre el catálogo YA MEZCLADO (base + alias), para
    # que los gemelos (🔍, 🌍, 🗓️…) también tengan sus dos variantes.
    for emoji, emoji_id in list(emojis.items()):
        if "\ufe0f" in emoji:
            emojis.setdefault(emoji.replace("\ufe0f", ""), emoji_id)
        else:
            emojis.setdefault(emoji + "\ufe0f", emoji_id)
    if EMOJIS_FILE.exists():
        try:
            extra = json.loads(EMOJIS_FILE.read_text(encoding="utf-8"))
            if isinstance(extra, dict):
                emojis.update({str(k): str(v) for k, v in extra.items()})
        except Exception:  # noqa: BLE001 — un JSON corrupto no rompe el bot
            pass
    return emojis


EMOJIS: dict[str, str] = _load_emojis()

# Los más largos primero: sin esto, «1️⃣» (3 codepoints) haría match parcial
# con claves cortas inexistentes y «✉️» rompería contra «✉».
_CLAVES_ORDENADAS: list[str] = sorted(EMOJIS, key=len, reverse=True)
_PATTERN = re.compile("|".join(re.escape(k) for k in _CLAVES_ORDENADAS))

# Tags ya convertidos: se protegen de una segunda pasada de pe().
_TAG_EMOJI = re.compile(r"<tg-emoji\b.*?</tg-emoji>", re.DOTALL)


def reload_emojis() -> None:
    """Recarga el catálogo (por si el propietario añadió emojis_premium.json)."""
    global EMOJIS, _PATTERN, _CLAVES_ORDENADAS
    EMOJIS = _load_emojis()
    _CLAVES_ORDENADAS = sorted(EMOJIS, key=len, reverse=True)
    _PATTERN = re.compile("|".join(re.escape(k) for k in _CLAVES_ORDENADAS))


def emoji_inicial(texto: str) -> str | None:
    """Primer emoji del catálogo con el que EMPIEZA el texto (iconos de botón)."""
    if not texto:
        return None
    for emoji in _CLAVES_ORDENADAS:
        if texto.startswith(emoji):
            return emoji
    return None


def emoji_de_id(emoji_id: str) -> str | None:
    """Glyph del catálogo asociado a un ID premium (degradación de botones).

    Si el ID tiene varias formas (con y sin U+FE0F), se prefiere la SIN
    selector: es la forma que usan las etiquetas del código, así que la
    degradación restaura la etiqueta exacta de origen.
    """
    con_variante: str | None = None
    for emoji, eid in EMOJIS.items():
        if eid == emoji_id:
            if "\ufe0f" not in emoji:
                return emoji
            if con_variante is None:
                con_variante = emoji
    return con_variante


def _convertir(texto: str) -> str:
    def _reemplazo(m: re.Match) -> str:
        emoji = m.group(0)
        emoji_id = EMOJIS.get(emoji)
        if not emoji_id:
            return emoji
        return f'<tg-emoji emoji-id="{emoji_id}">{emoji}</tg-emoji>'

    return _PATTERN.sub(_reemplazo, texto)


def pe(text: str) -> str:
    """Convierte los emojis conocidos del texto en emojis premium.

    El resto del texto pasa INTACTO: las pantallas ya construyen su HTML
    (<b>, <i>, <code>, <pre>) con el contenido dinámico escapado en origen,
    así que aquí no se escapa nada y no se toca ningún tag.

    v1.8.2: IDEMPOTENTE — los tramos ya convertidos (tags <tg-emoji> de una
    pasada anterior, p. ej. pe(…) concatenado antes de safe_edit) se
    conservan tal cual: llamar pe() dos veces nunca anida etiquetas.
    """
    if not text:
        return text
    partes: list[str] = []
    posicion = 0
    for tag in _TAG_EMOJI.finditer(text):
        partes.append(_convertir(text[posicion:tag.start()]))
        partes.append(tag.group(0))
        posicion = tag.end()
    partes.append(_convertir(text[posicion:]))
    return "".join(partes)


# Alias corto para pantallas: mismo convertidor.
conv = pe
