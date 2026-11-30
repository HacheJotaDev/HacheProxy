"""Guarda de regresión BUG-001 (v1.0.1): migraciones Alembic sobre PostgreSQL REAL.

Por qué existe: las 50 pruebas estándar usan SQLite (create_all desde los
modelos). SQLite acepta `DEFAULT 1` en columnas BOOLEAN por su tipado dinámico;
PostgreSQL lo rechaza (DatatypeMismatchError 42804) y la migración 0001 original
fallaba en la VPS real. Esta prueba ejecuta Alembic de verdad contra una base
VACÍA de PostgreSQL y verifica:

  1. `alembic upgrade head` completo desde cero.
  2. Ninguna columna booleana tiene default entero (true/false/NULL).
  3. Los server defaults booleanos aplican en INSERT sin especificar columnas.
  4. Round-trip `downgrade base` → `upgrade head`.

Uso (URL de una base de datos VACÍA; se destruye y recrea su esquema):
    TEST_POSTGRES_URL=postgresql+asyncpg://user:pass@host:5432/db_vacia \
        pytest tests/integration/test_postgres_migrations.py -v

Sin TEST_POSTGRES_URL se omite (la suite estándar sigue siendo SQLite).
Orquestación completa: scripts/validate-pg.sh
"""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

APP_ROOT = Path(__file__).resolve().parents[2]
URL = os.environ.get("TEST_POSTGRES_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not URL.startswith(("postgresql+asyncpg://", "postgres://", "postgresql://")),
    reason="Define TEST_POSTGRES_URL (BD VACÍA, postgresql+asyncpg://) para validar en PostgreSQL real",
)


def _alembic(*args: str) -> subprocess.CompletedProcess[str]:
    alembic_bin = Path(sys.executable).parent / "alembic"
    if not alembic_bin.exists():
        alembic_bin = Path(shutil.which("alembic") or "alembic")
    env = dict(os.environ, DATABASE_URL=URL, APP_ENV="development")
    return subprocess.run(
        [str(alembic_bin), *args], cwd=APP_ROOT, env=env,
        capture_output=True, text=True, timeout=180,
    )


def _pg() -> "asyncpg.Pool":  # type: ignore[name-defined]
    import asyncpg

    dsn = URL.replace("+asyncpg", "", 1)
    return asyncio.get_event_loop().run_until_complete(asyncpg.create_pool(dsn))


def _q(pool, sql: str, *args):
    return asyncio.get_event_loop().run_until_complete(pool.fetch(sql, *args))


def _qval(pool, sql: str, *args):
    return asyncio.get_event_loop().run_until_complete(pool.fetchval(sql, *args))


@pytest.mark.integration
def test_migraciones_completas_sobre_postgresql_real() -> None:
    # 1) upgrade head desde BD vacía (falló en v1.0.0 con DatatypeMismatchError)
    r = _alembic("upgrade", "head")
    assert r.returncode == 0, f"alembic upgrade head falló:\n{r.stdout}\n{r.stderr}"

    pool = _pg()
    try:
        # 2) Versión estampada y 13 tablas (12 + alembic_version)
        assert _qval(pool, "SELECT version_num FROM alembic_version") == "0002"
        n_tables = _qval(pool, "SELECT count(*) FROM pg_tables WHERE schemaname='public'")
        assert n_tables == 13, f"esperadas 13 tablas, hay {n_tables}"

        # 3) REGRESIÓN BUG-001: defaults booleanos solo true/false/NULL
        rows = _q(
            pool,
            """SELECT table_name, column_name, column_default
               FROM information_schema.columns
               WHERE data_type='boolean' AND table_schema='public'""",
        )
        assert rows, "no hay columnas booleanas; esquema incompleto"
        malos = [r for r in rows if r["column_default"] not in ("true", "false", None)]
        assert not malos, f"defaults booleanos enteros (BUG-001): {malos}"
        esperados = {
            ("products", "cost_is_final_resale"): "false",
            ("products", "available"): "true",
            ("products", "enabled"): "false",
            ("pricing_rules", "enabled"): "true",
            ("payments", "is_final"): "false",
            ("webhook_events", "signature_valid"): "false",
        }
        por_tabla = {(r["table_name"], r["column_name"]): r["column_default"] for r in rows}
        for (tabla, col), def_esperado in esperados.items():
            assert por_tabla.get((tabla, col)) == def_esperado, \
                f"{tabla}.{col} esperaba DEFAULT {def_esperado}, hay {por_tabla.get((tabla, col))}"

        # 4) Server defaults aplican en INSERT sin indicar booleanas
        rid = _qval(
            pool,
            """INSERT INTO products (provider, provider_product_id, category)
               VALUES ('hproxy', 'regression-test', 'residential') RETURNING id""",
        )
        fila = _q(pool, "SELECT cost_is_final_resale, available, enabled FROM products WHERE id=$1", rid)
        assert fila[0]["cost_is_final_resale"] is False
        assert fila[0]["available"] is True
        assert fila[0]["enabled"] is False
        # 5) REGRESIÓN v1.4.0 (BUG-01): coste tri-state y ciclo de vida.
        #    cost_cents es NULLABLE (pendiente de verificar ≠ $0.00) y las
        #    columnas nuevas existen y arrancan limpias.
        cols = {
            r["column_name"]: r["is_nullable"]
            for r in _q(
                pool,
                """SELECT column_name, is_nullable FROM information_schema.columns
                   WHERE table_name='products' AND table_schema='public'""",
            )
        }
        for col in ("state", "list_cents", "cost_verified_at"):
            assert col in cols, f"falta products.{col} (migración 0002)"
        assert cols.get("cost_cents") == "YES", "cost_cents debe ser NULLABLE"
        # Insertar coste NULL (pendiente de verificar) debe ser válido.
        asyncio.get_event_loop().run_until_complete(
            pool.execute("UPDATE products SET cost_cents=NULL, state='active' WHERE id=$1", rid)
        )
        val = _qval(pool, "SELECT cost_cents FROM products WHERE id=$1", rid)
        assert val is None
        asyncio.get_event_loop().run_until_complete(
            pool.execute("DELETE FROM products WHERE id=$1", rid)
        )
    finally:
        asyncio.get_event_loop().run_until_complete(pool.close())

    # 5) Round-trip downgrade → upgrade
    r = _alembic("downgrade", "base")
    assert r.returncode == 0, f"downgrade falló:\n{r.stderr}"
    r = _alembic("upgrade", "head")
    assert r.returncode == 0, f"upgrade tras downgrade falló:\n{r.stderr}"
