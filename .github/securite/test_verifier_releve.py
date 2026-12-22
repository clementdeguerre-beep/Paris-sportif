"""Tests de verifier_releve.py (bibliothèque standard) : python3 -m unittest discover -s .github/securite"""
from __future__ import annotations

import gzip
import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import verifier_releve as v

HEADER = ",".join(v.HEADER)
ROW = "2026-12-22 07:31:00,ev1,tennis_atp_test,2026-12-23 10:00:00,Joueur A,Joueur B,book_a,2026-12-22 07:30:00,1.8,2.1"
NAME = "20261222T073100Z.csv.gz"


def snapshot(rows: int = 2, header: str = HEADER) -> bytes:
    return gzip.compress(("\n".join([header] + [ROW] * rows) + "\n").encode())


class VerifierReleve(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name, "artefact")
        self.dest = Path(tmp.name, "depot", "data", "snapshots")
        self.src.mkdir()
        self.dest.mkdir(parents=True)

    def put(self, rel: str, data: bytes) -> Path:
        p = self.src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def run_check(self) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = v.main(["verifier_releve.py", str(self.src), str(self.dest)])
        return code, out.getvalue(), err.getvalue()

    def written(self) -> list[str]:
        return sorted(str(p.relative_to(self.dest)) for p in self.dest.rglob("*") if p.is_file())

    def assert_refused(self, why: str) -> None:
        code, out, err = self.run_check()
        self.assertEqual(code, 1, err)
        self.assertIn(why, err)
        self.assertEqual(self.written(), [], "rien ne doit être copié après un refus")

    def test_a_new_snapshot_is_copied(self) -> None:
        self.put(f"2026-12/{NAME}", snapshot())
        code, out, err = self.run_check()
        self.assertEqual((code, out.strip(), err), (0, f"2026-12/{NAME}", ""))
        self.assertEqual(self.written(), [f"2026-12/{NAME}"])

    def test_code_or_other_files_are_refused(self) -> None:
        for rel in ("2026-12/evil.py", "2026-12/20261222T073100Z.csv", "2026-12/.github.csv.gz",
                    f"2026-12/{NAME}.py", f"2026-12/x{NAME}"):
            with self.subTest(rel=rel):
                for p in self.src.glob("*/*"):
                    p.unlink()
                self.put(f"2026-12/{NAME}", snapshot())
                self.put(rel, snapshot())
                self.assert_refused("nom inattendu")

    def test_files_outside_a_month_folder_are_refused(self) -> None:
        for rel in (NAME, "src/tennisvalue/cli.py", "../x", "2026-13/" + NAME):
            with self.subTest(rel=rel):
                with tempfile.TemporaryDirectory() as d:
                    self.src = Path(d, "a")
                    self.src.mkdir()
                    if rel == "../x":
                        Path(d, "x").write_bytes(b"x")
                        os.symlink("../x", self.src / "2026-12")
                    else:
                        self.put(rel, snapshot())
                    self.assert_refused("seuls des dossiers AAAA-MM")

    def test_links_and_folders_inside_a_month_are_refused(self) -> None:
        target = Path(self.src.parent, "ailleurs.csv.gz")
        target.write_bytes(snapshot())
        (self.src / "2026-12").mkdir()
        os.symlink(target, self.src / "2026-12" / NAME)
        self.assert_refused("pas un fichier ordinaire")
        (self.src / "2026-12" / NAME).unlink()
        (self.src / "2026-12" / NAME).mkdir()
        self.assert_refused("pas un fichier ordinaire")

    def test_month_and_name_must_agree(self) -> None:
        self.put(f"2026-11/{NAME}", snapshot())
        self.assert_refused("nom inattendu")

    def test_existing_snapshots_are_never_rewritten(self) -> None:
        (self.dest / "2026-12").mkdir()
        (self.dest / "2026-12" / NAME).write_bytes(b"ancien")
        self.put(f"2026-12/{NAME}", snapshot())
        code, out, err = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("existe déjà", err)
        self.assertEqual((self.dest / "2026-12" / NAME).read_bytes(), b"ancien")

    def test_content_must_be_the_expected_csv(self) -> None:
        cases = {
            "pas un fichier gzip": b"#!/bin/sh\necho piege\n",
            "gzip illisible": b"\x1f\x8b" + b"\x00" * 30,
            "en-tête inattendu": snapshot(header="a,b,c"),
            "colonnes au lieu de": gzip.compress((HEADER + "\n" + ROW + ",en trop\n").encode()),
            "UTF-8": gzip.compress(HEADER.encode() + b"\n\xff\xfe\n"),
        }
        for why, data in cases.items():
            with self.subTest(why=why):
                self.put(f"2026-12/{NAME}", data)
                self.assert_refused(why)

    def test_size_limits(self) -> None:
        bomb = gzip.compress(HEADER.encode() + b"\n" + b"a" * (v.MAX_CSV + 10))
        self.put(f"2026-12/{NAME}", bomb)
        self.assert_refused("une fois décompressé")
        self.put(f"2026-12/{NAME}", b"\x1f\x8b" + os.urandom(v.MAX_GZ))
        self.assert_refused("octets")
        (self.src / "2026-12" / NAME).unlink()
        for i in range(v.MAX_FILES + 1):
            self.put(f"2026-12/202612{1 + i // 10:02d}T0731{i % 10:02d}Z.csv.gz", snapshot(1))
        self.assert_refused("relevés d'un coup")

    def test_an_empty_artifact_is_refused(self) -> None:
        self.assert_refused("aucun relevé")


if __name__ == "__main__":
    unittest.main()
