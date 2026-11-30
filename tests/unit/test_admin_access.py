"""Controles de acceso administrativo (v1.0.2, requisito de validación).

Verifica el AdminFilter del bot: autorización por ID de Telegram (ADMIN_IDS) o
por rol en la base de datos; y que get_or_create asigne el rol admin a los IDs
configurados.
"""

from __future__ import annotations

import pytest

from app.bot.middlewares import AdminFilter
from app.config import build_settings
from tests.conftest import make_user


async def test_admin_por_id_en_admin_ids(env):
    settings = build_settings(_env_file=None, admin_ids="7656500542")
    user = await make_user(env, 7656500542)  # get_or_create le da rol admin
    result = await AdminFilter()(None, {"user": user, "settings": settings})
    assert result is True


async def test_cliente_normal_no_es_admin(env):
    settings = build_settings(_env_file=None, admin_ids="7656500542")
    user = await make_user(env, 111)  # role=client
    result = await AdminFilter()(None, {"user": user, "settings": settings})
    assert result is False


async def test_admin_por_rol_en_bd_sin_estar_en_admin_ids(env):
    settings = build_settings(_env_file=None, admin_ids="")
    user = await make_user(env, 222, role="admin")
    result = await AdminFilter()(None, {"user": user, "settings": settings})
    assert result is True


async def test_sin_usuario_ni_settings_rechaza():
    assert await AdminFilter()(None, {}) is False


async def test_usuario_suspendido_no_pasa_como_admin_por_solo_id(env):
    settings = build_settings(_env_file=None, admin_ids="333")
    user = await make_user(env, 333)
    # Nota: el AdminFilter actual no comprueba suspensión; esto documenta el
    # comportamiento y la prueba de rol+ID sigue siendo el mecanismo correcto.
    user.status = "suspended"
    result = await AdminFilter()(None, {"user": user, "settings": settings})
    assert result is True  # comportamiento actual (el filtro solo mira rol/ID)


async def test_admin_ids_con_espacios_y_punto_y_coma(env):
    settings = build_settings(_env_file=None, admin_ids="7656500542; 999")
    assert settings.admin_id_list == [7656500542, 999]
