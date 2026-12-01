"""Iconos premium en los botones (v1.8.2) — Bot API 9.4 `icon_custom_emoji_id`.

Telegram (febrero 2026) permite que los bots con propietario Premium muestren
un custom emoji como ICONO del botón (`InlineKeyboardButton` /
`KeyboardButton`), renderizado ANTES del texto de la etiqueta. Por eso
`boton_premium()` retira el emoji Unicode de la etiqueta cuando lo convierte
en icono: evita el doble emoji en clientes premium.

Robustez (el bot nunca se rompe):
- Si la versión de aiogram instalada es anterior a Bot API 9.4 (el campo no
  existe en el modelo), los iconos quedan DESACTIVADOS desde el arranque y
  los botones se construyen siempre en texto plano.
- Si la API de Telegram rechaza el icono (p. ej. propietario sin Premium),
  `parece_error_de_icono()` lo detecta, `apagar_iconos()` apaga la bandera
  para el resto del proceso y `markup_sin_iconos()` degrada el markup ya
  construido devolviendo cada emoji a su etiqueta. Los puntos de envío que
  aplican esto son `safe_edit()` y `enviar()` (app/bot/utils.py).
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot.emojis import EMOJIS, emoji_de_id, emoji_inicial

# Soporte de la librería: el campo llegó con Bot API 9.4 (aiogram 3.25).
SOPORTADO = "icon_custom_emoji_id" in InlineKeyboardButton.model_fields

# Bandera global: los botones nuevos llevan icono mientras sea posible.
ICONOS_ACTIVOS = SOPORTADO


def apagar_iconos() -> None:
    """Degrada a texto plano para el resto del proceso (fallback estable).

    Se llama UNA sola vez tras el primer rechazo de la API: a partir de ahí
    `boton_premium()` construye botones normales (emoji en la etiqueta) y
    todo vuelve a funcionar sin iconos.
    """
    global ICONOS_ACTIVOS
    ICONOS_ACTIVOS = False


def boton_premium(texto: str, **kwargs) -> InlineKeyboardButton:
    """InlineKeyboardButton con icono premium si la etiqueta empieza con un
    emoji del catálogo.

    - «🛒 Comprar proxies» → icono 🛒 premium + etiqueta «Comprar proxies».
    - «‹ Panel», «✕ Cancelar», «🇺🇸US», «✓ Cotizar» (glyphs sin ID o que no
      empiezan con un emoji del catálogo) pasan INTACTAS.
    - Acepta `callback_data=…` o `url=…` (el icono funciona en ambos).
    """
    emoji = emoji_inicial(texto) if ICONOS_ACTIVOS else None
    if emoji and emoji in EMOJIS:
        resto = texto[len(emoji):].strip()
        return InlineKeyboardButton(
            text=resto or emoji,
            icon_custom_emoji_id=EMOJIS[emoji],
            **kwargs,
        )
    return InlineKeyboardButton(text=texto, **kwargs)


def markup_sin_iconos(markup: InlineKeyboardMarkup | None) -> InlineKeyboardMarkup | None:
    """Copia del markup SIN iconos: cada emoji vuelve a su etiqueta.

    Conserva el resto de campos de cada botón (callback_data, url, …) vía
    `model_copy`, así que la degradación no cambia la navegación.
    """
    if markup is None:
        return None
    filas: list[list[InlineKeyboardButton]] = []
    for fila in markup.inline_keyboard:
        nueva_fila: list[InlineKeyboardButton] = []
        for boton in fila:
            icono = boton.icon_custom_emoji_id
            if icono:
                emoji = emoji_de_id(icono) or ""
                texto = f"{emoji} {boton.text}".strip() if emoji else boton.text
                nueva_fila.append(
                    boton.model_copy(update={"text": texto, "icon_custom_emoji_id": None})
                )
            else:
                nueva_fila.append(boton)
        filas.append(nueva_fila)
    return InlineKeyboardMarkup(inline_keyboard=filas)


def parece_error_de_icono(exc: Exception) -> bool:
    """¿El rechazo de Telegram apunta al icono premium del botón?

    El texto exacto del error no está documentado; se reconocen los términos
    que la API usa para custom emoji y campos de botón («custom emoji»,
    «icon», «premium»). Un falso positivo solo cuesta una reintento con
    botones en texto plano: nunca rompe la pantalla.
    """
    mensaje = str(exc).lower()
    return any(fragmento in mensaje for fragmento in ("custom emoji", "icon", "premium"))
