"""Tests unitaires de l'auto-updater GitHub Releases."""

from __future__ import annotations

from pathlib import Path

from backend.updater import (
    AutoUpdater,
    build_windows_swap_script,
    cleanup_stale_update_files,
    is_newer_version,
    is_valid_pe_executable,
    parse_version,
    select_exe_asset,
)


def test_version_parsing_and_comparison():
    assert parse_version("v0.2.1") == (0, 2, 1)
    assert parse_version("0.2") == (0, 2)
    assert parse_version("v1.10.3-beta") == (1, 10, 3)

    assert is_newer_version("v0.2.1", "0.2") is True
    assert is_newer_version("0.10", "0.2") is True
    assert is_newer_version("v0.2.2", "v0.2.1") is True
    assert is_newer_version("0.2.0", "0.2") is False
    assert is_newer_version("0.2", "0.2.1") is False
    assert is_newer_version("v0.1", "0.2") is False


def test_select_exe_asset_and_pe_validation(tmp_path: Path):
    rel = {
        "tag_name": "v0.2.3",
        "assets": [
            {"name": "README.txt", "browser_download_url": "https://example.com/r", "size": 100},
            {"name": "OsuCoach.exe", "browser_download_url": "https://example.com/OsuCoach.exe", "size": 20_000_000},
        ],
    }
    asset = select_exe_asset(rel)
    assert asset is not None
    assert asset["name"] == "OsuCoach.exe"
    assert asset["size"] == 20_000_000

    # Faux fichier HTML (erreur réseau / 404) rejeté
    html_file = tmp_path / "bad.exe"
    html_file.write_bytes(b"<html>404 Not Found</html>" * 100)
    assert is_valid_pe_executable(html_file, min_bytes=16) is False

    # Fichier PE valide ('MZ') accepté seulement si taille exacte correspond
    pe_file = tmp_path / "good.exe"
    payload = b"MZ" + b"\x00" * 1022
    pe_file.write_bytes(payload)
    assert is_valid_pe_executable(pe_file, expected_size=1024, min_bytes=512) is True
    assert is_valid_pe_executable(pe_file, expected_size=2048, min_bytes=512) is False


def test_swap_script_handles_unicode_and_spaces_and_cleanup(tmp_path: Path):
    folder = tmp_path / "Téléchargements d'Osu"
    folder.mkdir(parents=True)
    exe = folder / "OsuCoach.exe"
    staged = folder / "OsuCoach.exe.new"
    old = folder / "OsuCoach.exe.old"
    part = folder / "OsuCoach.exe.part"
    script_file = tmp_path / "_apply_update.ps1"

    script = build_windows_swap_script(exe, staged, "v0.2.5", open_browser=False)
    # L'apostrophe doit être échappée pour PowerShell ('')
    assert "Téléchargements d''Osu" in script
    assert "OSUCOACH_NO_BROWSER = '1'" in script
    assert "OSUCOACH_JUST_UPDATED = '0.2.5'" in script
    assert "Move-Item -LiteralPath $target -Destination $backup -Force" in script

    # Nettoyage des fichiers temporaires d'update
    for f in (staged, old, part, script_file):
        f.write_bytes(b"tmp")
    cleanup_stale_update_files(exe_path=exe, data_dir=tmp_path)
    for f in (staged, old, part, script_file):
        assert not f.exists()


def test_updater_does_not_overwrite_in_dev_mode(monkeypatch):
    fake_release = {
        "tag_name": "v9.9.9",
        "html_url": "https://github.com/Kiinof/OsuCoach/releases/tag/v9.9.9",
        "body": "Nouvelle version",
        "assets": [
            {"name": "OsuCoach.exe", "browser_download_url": "https://example.com/OsuCoach.exe", "size": 19_000_000}
        ],
    }

    class _DummyResp:
        def raise_for_status(self):
            return None

        def json(self):
            return fake_release

    class _DummyClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url):
            return _DummyResp()

    import backend.updater as upd_mod
    monkeypatch.setattr(upd_mod.httpx, "Client", _DummyClient)

    u = AutoUpdater(repo="Kiinof/OsuCoach", current_version="0.2")
    st = u.check_now(auto_apply=True)
    assert st["state"] == "dev_mode"
    assert st["latest_version"] == "9.9.9"
