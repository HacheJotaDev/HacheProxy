"""Auto-actualización del bot desde GitHub (/updateBot, solo admins).

Diseño (v1.7.0):
- Funciona EN DOCKER y en VPS «bare metal»: NO depende de git ni del socket
  de Docker. Descarga el tarball oficial del repo (codeload vía API de
  GitHub), lo extrae a un staging temporal, valida la estructura y sustituye
  SOLO el código (app/, alembic/, VERSION, requirements.txt, alembic.ini,
  pyproject.toml). NUNCA toca .env, la base de datos ni archivos de datos.
- Tras copiar: `pip install -r requirements.txt` (mejor esfuerzo; si el
  contenedor no es escribible a nivel de sistema reintenta con --user) y
  `alembic upgrade head` (mejor esfuerzo; si falla queda avisado en la
  pantalla — el restart igualmente usa el nuevo código).
- Las operaciones BLOQUEANTES (extracción, pip, alembic) corren en hilos
  (asyncio.to_thread): el polling sigue vivo mientras instala.
- El reinicio es os.execv: el MISMO proceso pasa a ser `python -m app.main`
  (idéntico al CMD de Docker y al arranque del VPS). Con systemd/compose el
  proceso sigue vivo: same PID, misma configuración, cero downtime extra.
- La versión instalada se compara contra el remoto con el archivo VERSION
  (raw.githubusercontent), sin GitHub API salvo para el último commit.

Repositorio configurable: UPDATE_REPO / UPDATE_BRANCH / GITHUB_TOKEN (.env).
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.logging_setup import get_logger

logger = get_logger(__name__)

# Raíz del proyecto (app/services/updater.py → parents[2] = raíz).
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Código que se sustituye en cada actualización (estructura ejecutable).
SYNC_DIRS = ("app", "alembic")
SYNC_FILES = ("VERSION", "requirements.txt", "alembic.ini", "pyproject.toml")

# Documentación de acompañamiento (si el tarball la trae; nunca crítica).
EXTRA_FILES = ("README.md", "CHANGELOG.md")
EXTRA_DIRS = ("docs", "scripts", "deploy")


@dataclass
class RemoteState:
    ok: bool
    version: str = ""
    sha: str = ""
    subject: str = ""
    error: str = ""

    @property
    def label(self) -> str:
        if not self.ok:
            return "—"
        return self.version or (f"commit {self.sha}" if self.sha else "—")


@dataclass
class InstallReport:
    ok: bool
    old_version: str = ""
    new_version: str = ""
    pip_ok: bool = False
    alembic_ok: bool = False
    pip_detail: str = ""
    alembic_detail: str = ""
    error: str = ""


def local_version() -> str:
    """Versión instalada (VERSION > app.__version__)."""
    try:
        return (PROJECT_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001 — deployments mínimos
        from app import __version__

        return __version__


def _headers(settings) -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json"}
    token = (getattr(settings, "github_token", "") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _repo_parts(settings) -> tuple[str, str]:
    repo = (getattr(settings, "update_repo", "") or "HacheJotaDev/HacheProxy").strip("/")
    branch = (getattr(settings, "update_branch", "") or "main").strip()
    return repo, branch


async def fetch_remote(settings) -> RemoteState:
    """Versión publicada en GitHub (VERSION + último commit de la rama)."""
    repo, branch = _repo_parts(settings)
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True,
                                     headers=_headers(settings)) as client:
            r = await client.get(f"https://raw.githubusercontent.com/{repo}/{branch}/VERSION")
            version = r.text.strip() if r.status_code == 200 else ""
            r = await client.get(f"https://api.github.com/repos/{repo}/commits/{branch}")
            if r.status_code != 200:
                if version:
                    return RemoteState(ok=True, version=version)
                return RemoteState(ok=False, error=f"GitHub HTTP {r.status_code}")
            data = r.json()
            sha = str(data.get("sha", ""))[:10]
            subject = ((data.get("commit") or {}).get("message") or "").splitlines()[0][:120]
            return RemoteState(ok=True, version=version, sha=sha, subject=subject)
    except Exception as exc:  # noqa: BLE001 — sin red: la pantalla lo explica
        return RemoteState(ok=False, error=str(exc)[:200])


def is_newer(remote_version: str, current: str) -> bool:
    """Comparación semver simple (X.Y.Z); ignora prefijos 'v' y texto extra."""
    import re as _re

    def _triple(v: str) -> tuple[int, int, int] | None:
        m = _re.search(r"(\d+)\.(\d+)\.(\d+)", v or "")
        return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None

    a, b = _triple(remote_version), _triple(current)
    if a is None or b is None:
        return False
    return a > b


async def install(settings) -> InstallReport:
    """Descarga y aplica la última versión de la rama configurada."""
    old = local_version()
    repo, branch = _repo_parts(settings)
    with tempfile.TemporaryDirectory(prefix="hj-update-") as tmp:
        tmp_path = Path(tmp)
        # 1) Descarga del tarball oficial de la rama.
        try:
            async with httpx.AsyncClient(timeout=120, follow_redirects=True,
                                         headers=_headers(settings)) as client:
                r = await client.get(f"https://api.github.com/repos/{repo}/tarball/{branch}")
                r.raise_for_status()
                tar_path = tmp_path / "src.tar.gz"
                tar_path.write_bytes(r.content)
        except Exception as exc:  # noqa: BLE001
            return InstallReport(ok=False, old_version=old,
                                 error=f"Descarga fallida: {str(exc)[:200]}")

        # 2) Extracción segura (sin symlinks ni rutas absolutas), en hilo
        #    para no bloquear el polling mientras trabaja.
        try:
            stage = tmp_path / "stage"
            stage.mkdir()

            def _extract() -> None:
                with tarfile.open(tar_path, "r:gz") as tf:
                    tf.extractall(stage, filter="data")  # noqa: S202 — filtro "data"

            await asyncio.to_thread(_extract)
        except Exception as exc:  # noqa: BLE001
            return InstallReport(ok=False, old_version=old,
                                 error=f"Paquete inválido: {str(exc)[:200]}")

        root = next((p for p in stage.iterdir() if p.is_dir()), None)
        if root is None or not (root / "app" / "__init__.py").exists() \
                or not (root / "app" / "main.py").exists():
            return InstallReport(ok=False, old_version=old,
                                 error="El paquete no tiene la estructura esperada (app/).")

        new_version = ""
        try:
            new_version = (root / "VERSION").read_text(encoding="utf-8").strip()
        except Exception:  # noqa: BLE001
            pass

        # 3) Sustitución de código con copia de seguridad local y restauración
        #    si algo falla a mitad (el staging está en el MISMO tmp: los
        #    respaldos viven fuera de PROJECT_ROOT para no ensuciar el repo).
        backup = tmp_path / "backup"
        backup.mkdir()
        moved: list[tuple[Path, Path]] = []
        try:
            for name in SYNC_DIRS:
                _replace_dir(root / name, PROJECT_ROOT / name, backup / name, moved)
            for name in SYNC_FILES + EXTRA_FILES:
                _replace_file(root / name, PROJECT_ROOT / name, backup / name, moved)
            for name in EXTRA_DIRS:
                if (root / name).exists():
                    _replace_dir(root / name, PROJECT_ROOT / name, backup / name, moved)
        except Exception as exc:  # noqa: BLE001
            _restore(backup, moved)
            return InstallReport(ok=False, old_version=old, new_version=new_version,
                                 error=f"Instalación fallida (restaurado): {str(exc)[:200]}")

        # 4) Dependencias (mejor esfuerzo) y migraciones (mejor esfuerzo),
        #    en hilos: el bot sigue respondiendo mientras instala.
        pip_ok, pip_detail = await asyncio.to_thread(
            _run_cmd,
            [sys.executable, "-m", "pip", "install", "-q", "--no-input",
             "-r", str(PROJECT_ROOT / "requirements.txt")],
            300,
        )
        if not pip_ok:
            # Contenedores no escribibles a nivel de sistema (usuario sin root).
            pip_ok, pip_detail = await asyncio.to_thread(
                _run_cmd,
                [sys.executable, "-m", "pip", "install", "-q", "--no-input", "--user",
                 "-r", str(PROJECT_ROOT / "requirements.txt")],
                300,
            )
        alembic_ok, alembic_detail = await asyncio.to_thread(
            _run_cmd,
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            180, PROJECT_ROOT,
        )
        return InstallReport(
            ok=True, old_version=old, new_version=new_version or old,
            pip_ok=pip_ok, pip_detail=pip_detail,
            alembic_ok=alembic_ok, alembic_detail=alembic_detail,
        )


def _replace_dir(src: Path, dst: Path, backup_dst: Path, moved: list) -> None:
    if not src.is_dir():
        return
    if dst.is_dir():
        backup_dst.parent.mkdir(parents=True, exist_ok=True)
        if backup_dst.exists():
            shutil.rmtree(backup_dst)
        shutil.move(str(dst), str(backup_dst))
        moved.append((backup_dst, dst))
    shutil.copytree(src, dst)


def _replace_file(src: Path, dst: Path, backup_dst: Path, moved: list) -> None:
    if not src.is_file():
        return
    if dst.exists():
        backup_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dst, backup_dst)
        moved.append((backup_dst, dst))
    shutil.copy2(src, dst)


def _restore(backup: Path, moved: list[tuple[Path, Path]]) -> None:
    """Restaura al revés lo que se movió/copió (mejor esfuerzo)."""
    for backup_path, original in reversed(moved):
        try:
            if original.is_dir():
                shutil.rmtree(original, ignore_errors=True)
            elif original.exists():
                original.unlink()
            if backup_path.is_dir():
                shutil.move(str(backup_path), str(original))
            elif backup_path.is_file():
                shutil.copy2(backup_path, original)
        except Exception:  # noqa: BLE001 — restauración al máximo posible
            logger.exception("Restaurando %s tras fallo de instalación", original)


def _run_cmd(cmd: list[str], timeout: int, cwd: Path | None = None) -> tuple[bool, str]:
    try:
        proc = subprocess.run(  # noqa: S603 — argumentos fijos, sin shell
            cmd, capture_output=True, text=True, timeout=timeout,
            cwd=str(cwd) if cwd else None,
        )
        tail = ((proc.stderr or "") + (proc.stdout or ""))[-400:].strip()
        return proc.returncode == 0, tail
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)[:200]


def restart_process() -> None:
    """Reemplaza el proceso por `python -m app.main` (versión nueva).

    Antes del execv se vacían los logs. El propio OS cierra sockets y el
    bot vuelve a conectarse a Telegram al arrancar (drop_pending_updates).
    """
    logger.info("Reiniciando el proceso del bot (updateBot)…")
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        for handler in list(getattr(logger, "handlers", [])):
            try:
                handler.flush()
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    os.chdir(PROJECT_ROOT)
    os.environ["PYTHONUNBUFFERED"] = "1"
    os.execv(sys.executable, [sys.executable, "-m", "app.main"])
