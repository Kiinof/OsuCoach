"""Script canonique de compilation d'OsuCoach.exe (utilisé en local et par GitHub Actions)."""

from __future__ import annotations

import argparse
import io
import os
import re
import struct
import subprocess
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read_app_version() -> str:
    cfg = (ROOT / "backend" / "config.py").read_text(encoding="utf-8")
    m = re.search(r'^APP_VERSION\s*=\s*["\']([^"\']+)["\']', cfg, re.MULTILINE)
    return m.group(1) if m else "0.2"


def _create_osu_ico(ico_path: Path) -> None:
    """Génère l'icône Windows multi-tailles (cercle rose osu! #FF66AA + anneau blanc) sans dépendance externe."""
    ico_path.parent.mkdir(parents=True, exist_ok=True)

    def _make_png(size: int) -> bytes:
        cx = cy = (size - 1) / 2.0
        outer = size * 0.465
        ring = size * 0.355
        core = size * 0.165
        rows = bytearray()
        for y in range(size):
            rows.append(0)  # PNG filter type None
            for x in range(size):
                d = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
                if d <= outer:
                    if d >= ring:
                        r, g, b, a = 255, 255, 255, 255
                    elif d <= core:
                        r, g, b, a = 255, 255, 255, 235
                    else:
                        r, g, b, a = 255, 102, 170, 255
                else:
                    r, g, b, a = 0, 0, 0, 0
                rows.extend((r, g, b, a))

        def _chunk(ctype: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

        ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
        idat = zlib.compress(bytes(rows), level=9)
        return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")

    sizes = [16, 32, 48, 64, 128, 256]
    pngs = [_make_png(s) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = bytearray()
    for size, data in zip(sizes, pngs):
        w = 0 if size >= 256 else size
        h = 0 if size >= 256 else size
        entries.extend(struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    ico_path.write_bytes(header + bytes(entries) + b"".join(pngs))


def write_build_info(version: str, commit: str) -> Path:
    info_path = ROOT / "backend" / "_build_info.py"
    clean_ver = version.strip().lstrip("vV")
    clean_sha = commit.strip()[:40]
    info_path.write_text(
        f'"""Métadonnées générées automatiquement à la compilation."""\n\n'
        f'BUILD_VERSION = {clean_ver!r}\n'
        f'BUILD_COMMIT = {clean_sha!r}\n',
        encoding="utf-8",
    )
    return info_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Compile OsuCoach.exe avec PyInstaller")
    parser.add_argument("--version", default="", help="Numéro de version embarqué (ex: 0.2.1)")
    parser.add_argument("--commit", default="", help="SHA du commit Git")
    args = parser.parse_args()

    version = (args.version or _read_app_version()).strip().lstrip("vV")
    commit = (args.commit or os.getenv("GITHUB_SHA", "")).strip()

    ico_path = ROOT / "build" / "osucoach.ico"
    _create_osu_ico(ico_path)
    write_build_info(version, commit)

    entry = ROOT / "build" / "_entry.py"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(
        "import multiprocessing\n"
        "from backend.launcher import main\n\n"
        "if __name__ == '__main__':\n"
        "    multiprocessing.freeze_support()\n"
        "    main()\n",
        encoding="utf-8",
    )
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--noconsole",
        "--name",
        "OsuCoach",
        "--icon",
        str(ico_path),
        "--paths",
        str(ROOT),
        "--add-data",
        f"{ROOT / 'frontend'};frontend",
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        "--hidden-import",
        "uvicorn.protocols.websockets.auto",
        "--hidden-import",
        "uvicorn.lifespan.on",
        "--hidden-import",
        "websockets.legacy",
        "--hidden-import",
        "websockets.legacy.client",
        "--hidden-import",
        "websockets.legacy.server",
        "--hidden-import",
        "httpx",
        "--hidden-import",
        "backend._build_info",
        str(entry),
    ]
    print(f"Building OsuCoach.exe v{version} (commit={commit[:7] or 'local'})...")
    res = subprocess.run(cmd, cwd=str(ROOT))

    spec_path = ROOT / "OsuCoach.spec"
    if spec_path.is_file():
        spec_path.unlink(missing_ok=True)

    exe_path = ROOT / "dist" / "OsuCoach.exe"
    if res.returncode == 0 and exe_path.is_file():
        print(f"OK: {exe_path} ({exe_path.stat().st_size:,} bytes)")
    return res.returncode


if __name__ == "__main__":
    raise SystemExit(main())
