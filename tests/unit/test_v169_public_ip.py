"""v1.6.9 — detección automática de IP pública y callback IPN (modelo BotUlp).

Equivalencias con el proyecto BotUlp (referencia del titular):
- _detect_public_ip / _is_valid_ipv4  → config.py:98-199 de BotUlp
- ipn_base_url / ipn_callback_url     → construcción de la URL IPN
- resolve_ipn_callback_at_startup     → bot.py:303-316 de BotUlp (arranque)

Todo con red SIMULADA (urllib y socket parcheados): sin llamadas externas.
"""

from __future__ import annotations

import io
from unittest.mock import patch

import pytest

import app.main as app_main
from app.config import (
    Settings,
    _detect_public_ip,
    _is_valid_ipv4,
    build_settings,
    reset_public_ip_cache,
)

FAKE_IP = "203.0.113.77"  # TEST-NET-3: válida sintácticamente, no enruta


def _resp(body: str):
    ctx = io.BytesIO(body.encode())
    ctx.__enter__ = lambda self: self
    ctx.__exit__ = lambda self, *exc: None
    return ctx


@pytest.fixture(autouse=True)
def _clean_cache():
    reset_public_ip_cache()
    yield
    reset_public_ip_cache()


# ------------------------------------------------------------------ IPv4 válido


def test_is_valid_ipv4():
    assert _is_valid_ipv4("203.0.113.77")
    assert _is_valid_ipv4("0.0.0.0")
    assert not _is_valid_ipv4("")            # vacío
    assert not _is_valid_ipv4("<html>")      # respuesta de error HTML
    assert not _is_valid_ipv4("{json")       # cuerpo no IP
    assert not _is_valid_ipv4("999.1.1.1")   # octeto fuera de rango
    assert not _is_valid_ipv4("1.2.3")       # faltan octetos
    assert not _is_valid_ipv4("a.b.c.d")     # no numérico


# ------------------------------------------------------------------ detección con servicios externos


def test_detect_public_ip_first_service_wins():
    calls: list[str] = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        if "ipify" in req.full_url:
            return _resp(FAKE_IP)
        raise OSError("servicio caído")

    with patch("app.config.urllib.request.urlopen", fake_urlopen):
        assert _detect_public_ip() == FAKE_IP
    assert len(calls) == 1  # el primer servicio que responde gana


def test_detect_public_ip_falls_through_dead_services():
    def fake_urlopen(req, timeout=None):
        raise OSError("red caída")

    # socket de reserva: conecta y devuelve la IP de salida
    class FakeSock:
        def settimeout(self, t): ...
        def connect(self, addr): ...
        def getsockname(self): return (FAKE_IP, 0)
        def close(self): ...

    with patch("app.config.urllib.request.urlopen", fake_urlopen), \
         patch("app.config.socket.socket", lambda *a, **k: FakeSock()):
        assert _detect_public_ip() == FAKE_IP  # vía socket UDP de reserva


def test_detect_public_ip_result_is_cached():
    n = {"count": 0}

    def fake_urlopen(req, timeout=None):
        n["count"] += 1
        return _resp(FAKE_IP)

    with patch("app.config.urllib.request.urlopen", fake_urlopen):
        assert _detect_public_ip() == FAKE_IP
        assert _detect_public_ip() == FAKE_IP
    assert n["count"] == 1  # la caché evita repetir consultas


def test_detect_public_ip_rejects_html_and_keeps_trying():
    def fake_urlopen(req, timeout=None):
        if "ipify" in req.full_url:
            return _resp("<html>bloqueado</html>")  # respuesta basura
        if "ifconfig.me" in req.full_url:
            return _resp(FAKE_IP)
        raise OSError

    with patch("app.config.urllib.request.urlopen", fake_urlopen):
        assert _detect_public_ip() == FAKE_IP


def test_detect_public_ip_no_network_returns_empty():
    def fake_urlopen(req, timeout=None):
        raise OSError("sin salida a Internet")

    class FakeSock:
        def settimeout(self, t):
            raise OSError("sin red")

    with patch("app.config.urllib.request.urlopen", fake_urlopen), \
         patch("app.config.socket.socket", lambda *a, **k: FakeSock()):
        assert _detect_public_ip() == ""


# ------------------------------------------------------------------ resolución de la URL IPN


def test_ipn_base_url_prefers_public_base_url():
    s = build_settings(
        _env_file=None, public_base_url="https://bot.example.com/",
        auto_public_ip=FAKE_IP,
    )
    assert s.ipn_base_url == "https://bot.example.com"
    assert s.ipn_callback_url == (
        f"https://bot.example.com/webhook/nowpayments"
        + (f"/{s.nowpayments_ipn_path_token}" if s.nowpayments_ipn_path_token else "")
    )
    # el webhook de Telegram NUNCA usa la IP detectada (exige HTTPS real)
    assert s.telegram_webhook_url == "https://bot.example.com/webhook/telegram"


def test_ipn_callback_url_built_from_detected_ip():
    s = build_settings(
        _env_file=None, public_base_url="", auto_public_ip=FAKE_IP,
        api_port=8000, nowpayments_ipn_path_token="tok123",
    )
    assert s.ipn_base_url == f"http://{FAKE_IP}:8000"
    assert s.ipn_callback_url == f"http://{FAKE_IP}:8000/webhook/nowpayments/tok123"
    assert s.telegram_webhook_url is None  # sin dominio: no hay webhook Telegram


def test_ipn_callback_url_empty_without_domain_or_ip():
    s = build_settings(_env_file=None, public_base_url="", auto_public_ip="")
    assert s.ipn_base_url == ""
    assert s.ipn_callback_url is None


def test_detected_ip_respects_custom_api_port():
    s = build_settings(
        _env_file=None, public_base_url="", auto_public_ip=FAKE_IP, api_port=9443,
    )
    assert s.ipn_base_url == f"http://{FAKE_IP}:9443"


# ------------------------------------------------------------------ arranque (equivalente bot.py BotUlp)


async def test_startup_resolver_uses_domain_without_detection():
    s = build_settings(_env_file=None, public_base_url="https://bot.example.com")
    url = await app_main.resolve_ipn_callback_at_startup(s)
    assert url.startswith("https://bot.example.com/webhook/nowpayments")
    assert s.auto_public_ip == ""  # no se tocó la detección


async def test_startup_resolver_detects_ip_when_no_domain():
    def fake_urlopen(req, timeout=None):
        return _resp(FAKE_IP)

    s = build_settings(
        _env_file=None, public_base_url="", api_port=8000,
        nowpayments_ipn_path_token="tok123",
    )
    with patch("app.config.urllib.request.urlopen", fake_urlopen):
        url = await app_main.resolve_ipn_callback_at_startup(s)
    assert s.auto_public_ip == FAKE_IP
    assert url == f"http://{FAKE_IP}:8000/webhook/nowpayments/tok123"


async def test_startup_resolver_without_network_leaves_no_callback():
    def fake_urlopen(req, timeout=None):
        raise OSError("sin red")

    class FakeSock:
        def settimeout(self, t):
            raise OSError("sin red")

    s = build_settings(_env_file=None, public_base_url="")
    with patch("app.config.urllib.request.urlopen", fake_urlopen), \
         patch("app.config.socket.socket", lambda *a, **k: FakeSock()):
        url = await app_main.resolve_ipn_callback_at_startup(s)
    assert url == ""
    assert s.auto_public_ip == ""
    assert s.ipn_callback_url is None


# ------------------------------------------------------------------ validate_runtime


def test_validate_runtime_warns_when_direct_callback_is_not_reachable():
    s = build_settings(
        _env_file=None, public_base_url="", auto_public_ip=FAKE_IP,
        api_publish_bind="127.0.0.1", nowpayments_api_key="k",
        nowpayments_ipn_secret="sec",
    )
    text = "\n".join(s.validate_runtime())
    assert "API_PUBLISH_BIND=0.0.0.0" in text  # el puerto no es alcanzable


def test_validate_runtime_no_binding_warning_when_published():
    s = build_settings(
        _env_file=None, public_base_url="", auto_public_ip=FAKE_IP,
        api_publish_bind="0.0.0.0", nowpayments_api_key="k",
        nowpayments_ipn_secret="sec", nowpayments_ipn_path_token="tok",
    )
    text = "\n".join(s.validate_runtime())
    assert "API_PUBLISH_BIND=0.0.0.0" not in text
    assert "sin IP pública detectable" not in text


def test_validate_runtime_warns_when_no_ip_and_no_domain():
    s = build_settings(
        _env_file=None, public_base_url="", auto_public_ip="",
        nowpayments_api_key="k", nowpayments_ipn_secret="sec",
    )
    text = "\n".join(s.validate_runtime())
    assert "SIN callback IPN" in text  # reserva: recuperación manual


def test_validate_runtime_https_is_recommendation_not_requirement():
    s = build_settings(
        _env_file=None, public_base_url="http://mi-vps.example.com",
        nowpayments_api_key="k", nowpayments_ipn_secret="sec",
        nowpayments_ipn_path_token="tok",
    )
    text = "\n".join(s.validate_runtime())
    # v1.6.9: la docs oficiales NO exigen HTTPS para el callback IPN
    assert "RECOMIENDA HTTPS" in text
    assert "exigen HTTPS" not in text
