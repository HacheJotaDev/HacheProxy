"""Estados FSM (aiogram 3).

v1.6.11: la entrega de proxies ya NO usa FSM — todo el contexto viaja en
callback_data (stateless), así que no hay sesiones que caduquen a mitad del
flujo ni estados huérfanos tras un reinicio. Solo la selección de cantidad de
compra mantiene estado, y únicamente para ofrecer la guía «todo por botones»
si el usuario teclea texto.
"""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class PurchaseStates(StatesGroup):
    waiting_quantity = State()  # v1.6.0: waiting_currency fuera (moneda en la página)


class AdminStates(StatesGroup):
    waiting_value = State()   # intent definido en fsm_data["intent"]
