"""Regresión estática de migraciones (familia BUG-001) — sin PostgreSQL.

Complementa a tests/integration/test_postgres_migrations.py (que exige
TEST_POSTGRES_URL y no puede ejecutarse en todos los entornos). Aquí se
verifica estáticamente, sobre el propio código de las migraciones:

1. Ninguna columna Boolean usa un default entero (PostgreSQL 16 lo rechaza
   con DatatypeMismatchError 42804; SQLite lo tolera — por eso la suite
   estándar no lo detectaba).
2. La cadena down_revision de las migraciones es lineal y sin duplicados
   (ningún archivo queda huérfano ni con dos ramas).
"""

from __future__ import annotations

import re
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "alembic" / "versions"


def _migration_files() -> list[Path]:
    return sorted(p for p in MIGRATIONS_DIR.glob("*.py") if p.name != "__init__.py")


def test_ninguna_columna_booleana_con_default_entero():
    """server_default de un Boolean debe ser true/false/text(), nunca 1/0."""
    offenders = []
    pattern = re.compile(
        r"(sa\.Boolean\([^)]*server_default\s*=\s*)([^,\)]+)", re.IGNORECASE | re.DOTALL
    )
    for path in _migration_files():
        content = path.read_text(encoding="utf-8")
        for match in pattern.finditer(content):
            default = match.group(2).strip()
            if re.fullmatch(r"[01](\.0)?", default):
                offenders.append((path.name, default))
    assert not offenders, f"Defaults enteros en Boolean (rompe PostgreSQL 16): {offenders}"


def test_todos_los_booleanos_usan_defaults_sa():
    """Los Boolean declarados con server_default usan sa_true/sa_false/text."""
    for path in _migration_files():
        content = path.read_text(encoding="utf-8")
        for match in re.finditer(r"sa\.Boolean\([^)]*server_default\s*=\s*([^,\)]+)", content):
            default = match.group(1).strip()
            assert any(
                token in default
                for token in ("sa_true()", "sa_false()", 'text("', "'true'", "'false'", "true", "false")
            ), (path.name, default)


def test_cadena_de_migraciones_lineal_y_completa():
    files = _migration_files()
    assert files, "No hay migraciones que verificar"
    revisions: dict[str, str] = {}
    down_revisions: dict[str, str] = {}
    for path in files:
        content = path.read_text(encoding="utf-8")
        revision = re.search(r"^revision(?::\s*str)?\s*=\s*[\"']([^\"']+)[\"']", content, re.M)
        down = re.search(r"^down_revision(?::[^=]*)?\s*=\s*(.+)$", content, re.M)
        assert revision, f"{path.name}: falta revision"
        rev = revision.group(1)
        assert rev not in revisions, f"Revisión duplicada: {rev}"
        revisions[rev] = path.name
        raw_down = (down.group(1).strip() if down else "None").rstrip(",")
        if raw_down in ("None", "None  # type: ignore[assignment]"):
            down_revisions[rev] = None
        else:
            match = re.search(r"[\"']([^\"']+)[\"']", raw_down)
            assert match, f"{path.name}: down_revision no reconocible: {raw_down}"
            down_revisions[rev] = match.group(1)

    # Cada down_revision apunta a una revisión existente (sin huérfanos).
    for rev, down in down_revisions.items():
        if down is not None:
            assert down in revisions, f"down_revision {down} de {revisions[rev]} no existe"

    # Exactamente una migración raíz (down_revision None): cadena lineal.
    roots = [rev for rev, down in down_revisions.items() if down is None]
    assert len(roots) == 1, f"Hay {len(roots)} raíces: {roots}"
    # Y cada revisión tiene como máximo un hijo (sin ramas).
    children: dict[str, int] = {}
    for down in down_revisions.values():
        if down is not None:
            children[down] = children.get(down, 0) + 1
    assert all(count == 1 for count in children.values()), children
