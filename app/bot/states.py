"""Estados FSM (aiogram 3)."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class PurchaseStates(StatesGroup):
    waiting_quantity = State()
    waiting_currency = State()


class SupportStates(StatesGroup):
    waiting_subject = State()
    waiting_message = State()


class DeliveryStates(StatesGroup):
    waiting_count = State()


class AdminStates(StatesGroup):
    waiting_value = State()   # intent definido en fsm_data["intent"]
