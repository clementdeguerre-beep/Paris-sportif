"""Icône et raccourci du lanceur (ChromeOS) : icône ronde, raccourci remplacé quand l'icône change."""
import os
import re
import struct
import subprocess
import zlib
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
ICON = PROJECT / "src/patrimoine/web/static/logo-rond.png"
SHORTCUT = re.compile(r"patrimoine-[0-9a-f]{12}\.desktop")
LANCER_CHECK = 'if [ -n "$(old_shortcuts)" ]; then'          # test fait par scripts/lancer.sh à chaque lancement


def png_alpha(path: Path) -> tuple[int, int, list[bytearray]]:
    """Décode un PNG RVBA 8 bits non entrelacé (le format de l'icône) ; renvoie largeur, hauteur, alpha[y][x]."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat = 8, b""
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            w, h, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", body)
            assert (depth, color, interlace) == (8, 6, 0)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    raw, stride = zlib.decompress(idat), w * 4
    alpha, prev = [], bytearray(stride)
    for y in range(h):
        kind, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a, b = line[i - 4] if i >= 4 else 0, prev[i]
            c = prev[i - 4] if i >= 4 else 0
            if kind == 1:
                line[i] = (line[i] + a) & 255
            elif kind == 2:
                line[i] = (line[i] + b) & 255
            elif kind == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif kind == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        alpha.append(line[3::4])
        prev = line
    return w, h, alpha


def test_launcher_icon_is_a_full_disc():
    """ChromeOS pose les icônes qui ne sont pas rondes sur un disque blanc : l'icône doit être un disque plein."""
    w, h, alpha = png_alpha(ICON)
    assert w == h == 512
    r = w / 2
    for y in range(h):
        for x in range(w):
            d = ((x + 0.5 - r) ** 2 + (y + 0.5 - r) ** 2) ** 0.5
            if d > r:
                assert alpha[y][x] <= 40, (x, y)              # rien de visible hors du disque
            elif d < r - 4:
                assert alpha[y][x] == 255, (x, y)             # le disque est plein jusqu'au bord


def run(home: Path, script: str) -> str:
    return subprocess.run(["bash", "-c", "set -euo pipefail; source scripts/commun.sh; " + script], cwd=PROJECT,
                          env={**os.environ, "HOME": str(home)}, capture_output=True, text=True, check=True).stdout


def shortcuts(home: Path) -> list[str]:
    return sorted(p.name for p in (home / ".local/share/applications").glob("*.desktop"))


def test_shortcut_points_to_the_launcher_and_the_round_icon(tmp_path):
    run(tmp_path, "write_shortcut")
    [name] = shortcuts(tmp_path)
    assert SHORTCUT.fullmatch(name)
    text = (tmp_path / ".local/share/applications" / name).read_text()
    assert f"Exec={PROJECT}/scripts/lancer.sh\n" in text and f"Icon={ICON}\n" in text
    assert run(tmp_path, "old_shortcuts") == ""


def test_old_shortcuts_are_replaced_and_other_files_left_alone(tmp_path):
    apps = tmp_path / ".local/share/applications"
    apps.mkdir(parents=True)
    for name in ("patrimoine.desktop", "patrimoine-cairn.desktop"):     # raccourcis des versions précédentes
        (apps / name).write_text(f"[Desktop Entry]\nName=Patrimoine\nExec={PROJECT}/scripts/lancer.sh\nIcon=/x.png\n")
    (apps / "patrimoine-notes.desktop").write_text("[Desktop Entry]\nName=Notes\nExec=/usr/bin/notes\n")
    (apps / "autre.desktop").write_text(f"[Desktop Entry]\nName=Autre\nExec={PROJECT}/scripts/lancer.sh\n")
    assert LANCER_CHECK in (PROJECT / "scripts/lancer.sh").read_text()
    migrate = LANCER_CHECK + " write_shortcut; fi"
    run(tmp_path, migrate)
    files = shortcuts(tmp_path)
    assert "patrimoine.desktop" not in files and "patrimoine-cairn.desktop" not in files
    assert "patrimoine-notes.desktop" in files and "autre.desktop" in files
    assert len([f for f in files if SHORTCUT.fullmatch(f)]) == 1
    before = {p.name: p.stat().st_mtime_ns for p in apps.iterdir()}
    run(tmp_path, migrate)                                    # lancement suivant : rien ne change
    assert {p.name: p.stat().st_mtime_ns for p in apps.iterdir()} == before


def test_launcher_creates_no_shortcut_when_there_was_none(tmp_path):
    run(tmp_path, LANCER_CHECK + " write_shortcut; fi")
    assert not (tmp_path / ".local/share/applications").exists()


def test_dependencies_are_reinstalled_only_when_they_change(tmp_path):
    stamp = tmp_path / "installees"
    check = f"DEPS_STAMP={stamp}; if deps_up_to_date; then echo oui; else echo non; fi"
    assert run(tmp_path, check).strip() == "non"              # jamais installées
    run(tmp_path, f"DEPS_STAMP={stamp}; deps_signature > $DEPS_STAMP")
    assert run(tmp_path, check).strip() == "oui"              # rien n'a changé : pas de pip au lancement
    stamp.write_text("0123456789abcdef\n")                    # requirements.lock ou pyproject.toml modifié
    assert run(tmp_path, check).strip() == "non"
