"""v1.6.9 — consistencia de versión entre las 3 fuentes.

El commit v1.6.8 anunció «v1.6.7» al arrancar: app/__init__.py no se
actualizó junto con VERSION y pyproject.toml. Este test garantiza que las
tres fuentes coincidan SIEMPRE (el arranque anuncia __version__, el
Dockerfile copia VERSION y pyproject es la metadato del paquete).
"""

from __future__ import annotations

import pathlib
import re

import tomllib

import app

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_version_sources_are_aligned():
    version_code = app.__version__

    version_file = (PROJECT_ROOT / "VERSION").read_text(encoding="utf-8").strip()

    pyproject_text = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject_text, re.MULTILINE)
    assert match, "pyproject.toml sin campo version"
    version_pyproject = match.group(1)

    assert version_code == version_file == version_pyproject, (
        "Versiones desalineadas: "
        f"app/__init__.py={version_code} · VERSION={version_file} · "
        f"pyproject.toml={version_pyproject}. "
        "Actualiza las TRES fuentes en cada release (el arranque anuncia "
        "__version__: una deriva hace que el log muestre una versión antigua)."
    )


def test_version_is_valid_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+", app.__version__), (
        f"«{app.__version__}» no es semver X.Y.Z"
    )


def test_changelog_announces_current_version():
    changelog = (PROJECT_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{app.__version__}]" in changelog, (
        f"CHANGELOG.md sin entrada para {app.__version__}: toda versión "
        "publicada debe tener su entrada."
    )


def test_pyproject_is_valid_toml():
    data = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["version"] == app.__version__
