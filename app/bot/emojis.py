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
  escapado con `esc()`, así que aquí NO se escapa nada).
- Los botones inline NO soportan entidades: sus etiquetas siguen usando el
  emoji Unicode normal.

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
# propietario (mismo formato que emojis_premium.json). Duplicados de la
# lista original (✉️, 💰, 🔒): se mantiene la ÚLTIMA aparición (igual que
# json.load).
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
    "🛡": "5931409969613116639",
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
    "💰": "5174808766972953705",
    "🔒": "5832546462478635761",
    "1️⃣": "5418150395509751203",
    "2️⃣": "5416066838154988064",
    "3️⃣": "5415583675809022417",
    "4️⃣": "5415809105757486109",
}

# Archivo opcional (mismo formato que el detector del propietario:
# {"✅": "5258...", ...}); se mezcla encima del catálogo base.
EMOJIS_FILE = Path("emojis_premium.json")


def _load_emojis() -> dict[str, str]:
    emojis = dict(EMOJIS_BASE)
    # Variantes con selector de variación (U+FE0F): muchos clientes envían
    # «⚙️» aunque la clave sea «⚙». Registrar AMBAS formas evita el símbolo
    # huérfano tras la etiqueta.
    for emoji, emoji_id in list(EMOJIS_BASE.items()):
        if len(emoji) == 1 and "\ufe0f" not in emoji:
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
_PATTERN = re.compile("|".join(re.escape(k) for k in sorted(EMOJIS, key=len, reverse=True)))


def reload_emojis() -> None:
    """Recarga el catálogo (por si el propietario añadió emojis_premium.json)."""
    global EMOJIS, _PATTERN
    EMOJIS = _load_emojis()
    _PATTERN = re.compile("|".join(re.escape(k) for k in sorted(EMOJIS, key=len, reverse=True)))


def pe(text: str) -> str:
    """Convierte los emojis conocidos del texto en emojis premium.

    El resto del texto pasa INTACTO: las pantallas ya construyen su HTML
    (<b>, <i>, <code>, <pre>) con el contenido dinámico escapado en origen,
    así que aquí no se escapa nada y no se toca ningún tag.
    """
    if not text:
        return text

    def _reemplazo(m: re.Match) -> str:
        emoji = m.group(0)
        emoji_id = EMOJIS.get(emoji)
        if not emoji_id:
            return emoji
        return f'<tg-emoji emoji-id="{emoji_id}">{emoji}</tg-emoji>'

    return _PATTERN.sub(_reemplazo, text)


# Alias corto para pantallas: mismo convertidor.
conv = pe
