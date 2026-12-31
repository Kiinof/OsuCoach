"""Auto-updater OsuCoach via GitHub Releases (vérification, téléchargement validé et remplacement à chaud)."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

from .config import BUILD_COMMIT, BUILD_VERSION, DATA_DIR, GITHUB_REPO

logger = logging.getLogger("osucoach.updater")

EXE_ASSET_NAME = "OsuCoach.exe"
MIN_VALID_EXE_BYTES = 1_000_000  # Un binaire PyInstaller fait ~15-25 Mo


def parse_version(version_str: str) -> tuple[int, ...]:
    """Convertit un tag de version ('v0.2.3', '0.2', 'v1.0.0-beta') en tuple d'entiers comparable."""
    cleaned = str(version_str or "").strip()
    if cleaned.lower().startswith("v"):
        cleaned = cleaned[1:]
    # Ne garde que la partie principale avant un éventuel suffixe '-rc1'
    main_part = cleaned.split("-", 1)[0]
    nums = [int(n) for n in re.findall(r"\d+", main_part)]
    return tuple(nums) if nums else (0,)


def is_newer_version(remote_version: str, current_version: str) -> bool:
    """Retourne True si remote_version est strictement supérieure à current_version."""
    r = parse_version(remote_version)
    c = parse_version(current_version)
    max_len = max(len(r), len(c))
    r_pad = r + (0,) * (max_len - len(r))
    c_pad = c + (0,) * (max_len - len(c))
    return r_pad > c_pad


def select_exe_asset(release_json: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Trouve l'asset OsuCoach.exe dans la réponse JSON d'une GitHub Release."""
    for asset in release_json.get("assets") or []:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if name.lower() == EXE_ASSET_NAME.lower() and url:
            return {
                "name": name,
                "url": url,
                "size": int(asset.get("size") or 0),
            }
    return None


def is_valid_pe_executable(
    path: Path,
    expected_size: Optional[int] = None,
    min_bytes: int = MIN_VALID_EXE_BYTES,
) -> bool:
    """Vérifie que le fichier téléchargé est bien un exécutable Windows PE ('MZ') complet."""
    try:
        if not path.is_file():
            return False
        size = path.stat().st_size
        if size < min_bytes:
            return False
        if expected_size and expected_size > 0 and size != expected_size:
            return False
        with path.open("rb") as fh:
            magic = fh.read(2)
        return magic == b"MZ"
    except OSError:
        return False


def cleanup_stale_update_files(exe_path: Optional[Path] = None, data_dir: Path = DATA_DIR) -> None:
    """Supprime les fichiers temporaires laissés par une mise à jour précédente."""
    candidates: list[Path] = [data_dir / "_apply_update.ps1"]
    if exe_path is not None:
        candidates.extend([
            exe_path.with_name(exe_path.name + ".old"),
            exe_path.with_name(exe_path.name + ".part"),
            exe_path.with_name(exe_path.name + ".new"),
        ])
    for item in candidates:
        try:
            if item.is_file():
                item.unlink(missing_ok=True)
        except OSError:
            pass


def _ps_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_windows_swap_script(
    exe_path: Path,
    new_exe_path: Path,
    target_version: str,
    *,
    open_browser: bool = False,
) -> str:
    """Construit un script PowerShell UTF-8 sûr pour remplacer l'exécutable après sa fermeture."""
    target_q = _ps_single_quote(str(exe_path))
    new_q = _ps_single_quote(str(new_exe_path))
    old_q = _ps_single_quote(str(exe_path.with_name(exe_path.name + ".old")))
    workdir_q = _ps_single_quote(str(exe_path.parent))
    ver_q = _ps_single_quote(str(target_version).lstrip("vV"))
    no_browser_line = "$env:OSUCOACH_NO_BROWSER = '1'" if not open_browser else "$env:OSUCOACH_NO_BROWSER = '0'"

    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"$target = {target_q}\n"
        f"$staged = {new_q}\n"
        f"$backup = {old_q}\n"
        f"$workdir = {workdir_q}\n"
        "$swapped = $false\n"
        "for ($i = 0; $i -lt 40; $i++) {\n"
        "    Start-Sleep -Milliseconds 500\n"
        "    if (-not (Test-Path -LiteralPath $staged)) { break }\n"
        "    try {\n"
        "        if (Test-Path -LiteralPath $backup) {\n"
        "            Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue\n"
        "        }\n"
        "        Move-Item -LiteralPath $target -Destination $backup -Force\n"
        "        try {\n"
        "            Move-Item -LiteralPath $staged -Destination $target -Force\n"
        "            $swapped = $true\n"
        "            break\n"
        "        } catch {\n"
        "            if ((Test-Path -LiteralPath $backup) -and -not (Test-Path -LiteralPath $target)) {\n"
        "                Move-Item -LiteralPath $backup -Destination $target -Force -ErrorAction SilentlyContinue\n"
        "            }\n"
        "        }\n"
        "    } catch {\n"
        "        # Le processus principal ou le bootloader PyInstaller tient encore le fichier\n"
        "    }\n"
        "}\n"
        "if ($swapped) {\n"
        "    Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue\n"
        f"    {no_browser_line}\n"
        f"    $env:OSUCOACH_JUST_UPDATED = {ver_q}\n"
        "    Start-Process -FilePath $target -WorkingDirectory $workdir\n"
        "}\n"
        "Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue\n"
    )


def _is_dir_writable(directory: Path) -> bool:
    probe = directory / f".osucoach_write_test_{os.getpid()}"
    try:
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


class AutoUpdater:
    """Gère la vérification, le téléchargement silencieux et l'auto-remplacement d'OsuCoach.exe."""

    def __init__(self, repo: str = GITHUB_REPO, current_version: str = BUILD_VERSION) -> None:
        self.repo = repo
        self.current_version = current_version
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._loop_thread: Optional[threading.Thread] = None
        self._on_request_exit: Optional[Callable[[], None]] = None
        self._is_busy_fn: Optional[Callable[[], bool]] = None
        self._staged_path: Optional[Path] = None
        self._staged_version: Optional[str] = None

        just_updated = os.getenv("OSUCOACH_JUST_UPDATED", "").strip() or None
        self._status: dict[str, Any] = {
            "current_version": current_version,
            "build_commit": BUILD_COMMIT,
            "frozen": bool(getattr(sys, "frozen", False)),
            "state": "idle",
            "latest_version": None,
            "release_url": f"https://github.com/{repo}/releases/latest",
            "release_notes": "",
            "progress_pct": 0,
            "message": "",
            "last_checked_at": None,
            "just_updated_to": just_updated,
        }

    def configure(
        self,
        *,
        on_request_exit: Optional[Callable[[], None]] = None,
        is_busy_fn: Optional[Callable[[], bool]] = None,
    ) -> None:
        with self._lock:
            if on_request_exit is not None:
                self._on_request_exit = on_request_exit
            if is_busy_fn is not None:
                self._is_busy_fn = is_busy_fn

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def _set_status(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            self._status.update(kwargs)
            return dict(self._status)

    def _is_player_busy(self) -> bool:
        fn = self._is_busy_fn
        if fn is None:
            return False
        try:
            return bool(fn())
        except Exception:
            return False

    def _latest_release_url(self) -> str:
        return f"https://api.github.com/repos/{self.repo}/releases/latest"

    def check_now(self, *, auto_apply: bool = True) -> dict[str, Any]:
        """Vérifie GitHub Releases ; si frozen + nouvelle version + auto_apply, télécharge et applique."""
        with self._lock:
            if self._status["state"] in ("checking", "downloading", "installing"):
                return dict(self._status)
            self._status["state"] = "checking"
            self._status["message"] = "Vérification des mises à jour sur GitHub..."

        headers = {
            "User-Agent": f"OsuCoach/{self.current_version}",
            "Accept": "application/vnd.github+json",
        }
        try:
            with httpx.Client(headers=headers, follow_redirects=True, timeout=15.0) as client:
                resp = client.get(self._latest_release_url())
                resp.raise_for_status()
                release = resp.json()
        except Exception as exc:
            logger.warning("Vérification de mise à jour impossible : %s", exc)
            return self._set_status(
                state="error",
                last_checked_at=time.time(),
                message="Impossible de contacter GitHub pour vérifier les mises à jour.",
            )

        tag_name = str(release.get("tag_name") or "").strip()
        remote_ver = tag_name.lstrip("vV") or tag_name
        html_url = str(release.get("html_url") or f"https://github.com/{self.repo}/releases/latest")
        notes = str(release.get("body") or "")[:600]
        asset = select_exe_asset(release)

        if not tag_name or not is_newer_version(remote_ver, self.current_version):
            logger.info("OsuCoach v%s est à jour (dernière release GitHub : %s).", self.current_version, tag_name or "aucune")
            return self._set_status(
                state="up_to_date",
                latest_version=remote_ver or self.current_version,
                release_url=html_url,
                release_notes=notes,
                progress_pct=0,
                last_checked_at=time.time(),
                message=f"OsuCoach v{self.current_version} est à jour.",
            )

        if not asset:
            return self._set_status(
                state="available",
                latest_version=remote_ver,
                release_url=html_url,
                release_notes=notes,
                last_checked_at=time.time(),
                message=f"Version v{remote_ver} détectée (binaire OsuCoach.exe en cours de build sur GitHub).",
            )

        is_frozen = bool(getattr(sys, "frozen", False)) and sys.platform == "win32"
        if not is_frozen:
            return self._set_status(
                state="dev_mode",
                latest_version=remote_ver,
                release_url=html_url,
                release_notes=notes,
                last_checked_at=time.time(),
                message=f"Version v{remote_ver} disponible sur GitHub (mode dev : pas d'auto-remplacement).",
            )

        self._set_status(
            state="available",
            latest_version=remote_ver,
            release_url=html_url,
            release_notes=notes,
            last_checked_at=time.time(),
            message=f"Mise à jour v{remote_ver} disponible !",
        )

        if not auto_apply:
            return self.get_status()

        return self._download_and_apply(asset, remote_ver, html_url)

    def _download_and_apply(self, asset: dict[str, Any], remote_ver: str, release_url: str) -> dict[str, Any]:
        exe_path = Path(sys.executable).resolve()
        if not _is_dir_writable(exe_path.parent):
            logger.warning("Dossier %s non inscriptible : auto-update ignoré.", exe_path.parent)
            return self._set_status(
                state="permission_denied",
                release_url=release_url,
                message=f"Mise à jour v{remote_ver} dispo, mais le dossier d'OsuCoach.exe est protégé en écriture.",
            )

        part_path = exe_path.with_name(exe_path.name + ".part")
        staged_path = exe_path.with_name(exe_path.name + ".new")
        expected_size = int(asset.get("size") or 0)

        self._set_status(
            state="downloading",
            progress_pct=0,
            message=f"Téléchargement d'OsuCoach v{remote_ver}...",
        )
        logger.info("Téléchargement automatique d'OsuCoach v%s (%s)...", remote_ver, asset["url"])

        headers = {"User-Agent": f"OsuCoach/{self.current_version}"}
        try:
            with httpx.Client(headers=headers, follow_redirects=True, timeout=180.0) as client:
                with client.stream("GET", asset["url"]) as dl:
                    dl.raise_for_status()
                    total = expected_size or int(dl.headers.get("content-length") or 0)
                    downloaded = 0
                    with part_path.open("wb") as fh:
                        for chunk in dl.iter_bytes(chunk_size=131072):
                            if not chunk:
                                continue
                            fh.write(chunk)
                            downloaded += len(chunk)
                            if total > 0:
                                pct = min(99, int(downloaded * 100 / total))
                                self._set_status(progress_pct=pct)

            if not is_valid_pe_executable(part_path, expected_size=expected_size or None):
                part_path.unlink(missing_ok=True)
                raise ValueError("Exécutable téléchargé invalide ou incomplet")

            if staged_path.exists():
                staged_path.unlink(missing_ok=True)
            part_path.replace(staged_path)
            self._staged_path = staged_path
            self._staged_version = remote_ver
        except Exception as exc:
            logger.warning("Échec du téléchargement de la mise à jour v%s : %s", remote_ver, exc)
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            return self._set_status(
                state="error",
                progress_pct=0,
                message=f"Téléchargement de v{remote_ver} échoué (réessai plus tard).",
            )

        # Ne jamais interrompre une map en cours !
        if self._is_player_busy():
            logger.info("Mise à jour v%s prête — attente de la fin de la map en cours...", remote_ver)
            self._set_status(
                state="waiting_for_idle",
                progress_pct=100,
                message=f"OsuCoach v{remote_ver} prêt — redémarrage automatique dès la fin de ta map.",
            )
            while not self._stop_event.is_set() and self._is_player_busy():
                time.sleep(2.0)
            if self._stop_event.is_set():
                return self.get_status()
            # Petit délai pour laisser le rapport post-map s'enregistrer dans SQLite
            time.sleep(3.0)

        return self.apply_staged_now()

    def apply_staged_now(self) -> dict[str, Any]:
        """Lance le script PowerShell caché de remplacement et demande l'arrêt propre d'OsuCoach."""
        exe_path = Path(sys.executable).resolve()
        staged_path = self._staged_path or exe_path.with_name(exe_path.name + ".new")
        target_ver = self._staged_version or str(self._status.get("latest_version") or "")

        if not staged_path.is_file() or not is_valid_pe_executable(staged_path):
            return self._set_status(
                state="error",
                message="Aucun fichier de mise à jour prêt à installer.",
            )

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        script_path = DATA_DIR / "_apply_update.ps1"
        script_text = build_windows_swap_script(
            exe_path=exe_path,
            new_exe_path=staged_path,
            target_version=target_ver,
            open_browser=False,
        )
        script_path.write_text(script_text, encoding="utf-8-sig")

        self._set_status(
            state="installing",
            progress_pct=100,
            message=f"Installation d'OsuCoach v{target_ver} et redémarrage...",
        )
        logger.info("Application de la mise à jour v%s via %s", target_ver, script_path)

        creationflags = (
            subprocess.CREATE_NO_WINDOW
            | subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP
            if sys.platform == "win32"
            else 0
        )
        try:
            subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-WindowStyle",
                    "Hidden",
                    "-File",
                    str(script_path),
                ],
                cwd=str(DATA_DIR),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=creationflags,
            )
        except Exception as exc:
            logger.error("Impossible de lancer le script de mise à jour : %s", exc)
            return self._set_status(
                state="error",
                message="Impossible de lancer l'installeur de mise à jour.",
            )

        exit_cb = self._on_request_exit
        if exit_cb is not None:
            # Laisse ~400ms pour que la réponse HTTP/WS éventuelle parte vers le navigateur
            threading.Timer(0.4, exit_cb).start()
        return self.get_status()

    def start_background_loop(self, initial_delay: float = 2.5, interval_sec: float = 1800.0) -> None:
        """Démarre la boucle d'auto-update en arrière-plan (au lancement + toutes les 30 min)."""
        if os.getenv("OSUCOACH_DISABLE_AUTO_UPDATE", "").strip().lower() in ("1", "true", "yes"):
            logger.info("Auto-update désactivé via OSUCOACH_DISABLE_AUTO_UPDATE.")
            return
        if self._loop_thread is not None and self._loop_thread.is_alive():
            return

        if getattr(sys, "frozen", False):
            cleanup_stale_update_files(Path(sys.executable).resolve(), DATA_DIR)

        self._stop_event.clear()

        def _worker() -> None:
            if self._stop_event.wait(initial_delay):
                return
            while not self._stop_event.is_set():
                try:
                    status = self.check_now(auto_apply=True)
                    if status.get("state") == "installing":
                        return
                except Exception as exc:
                    logger.warning("Erreur boucle auto-update : %s", exc)
                if self._stop_event.wait(interval_sec):
                    return

        self._loop_thread = threading.Thread(target=_worker, name="osucoach-updater", daemon=True)
        self._loop_thread.start()

    def stop(self) -> None:
        self._stop_event.set()


updater = AutoUpdater()
