"""Installeur (décision D5, faille A2-50) : un téléchargement coupé n'exécute rien ; il n'installe qu'une empreinte de
commit complète, prise sur la branche de Patrimoine, et exactement ce commit (vérifié par git).

Avant (A2-50) : coupé juste après « main », l'installeur s'exécutait sans l'empreinte demandée et installait le
dernier état de la branche, sans vérification. Les tests jouent GitHub avec un dépôt git local : aucun accès réseau.
"""
import random
import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT / "scripts/install_chromebook.sh"
BRANCH = "claude/magical-cray-hh3qpu"
GITHUB = "https://github.com/clementdeguerre-beep/Paris-sportif"
SHA = "0123456789abcdef0123456789abcdef01234567"


def stub(bin_dir: Path, name: str, log: Path, body: str = "") -> None:
    """Commande remplacée : chaque appel est noté dans le journal du test."""
    path = bin_dir / name
    path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n{body}exit 0\n')
    path.chmod(0o755)


def run_script(text: bytes, args: list[str], env: dict) -> subprocess.CompletedProcess:
    """Comme « bash <(curl …) EMPREINTE » : bash lit le script dans un tube, jusqu'où le téléchargement est allé."""
    return subprocess.run(["bash", "/dev/stdin", *args], input=text, env=env, capture_output=True, timeout=60)


# --------------------------------------------------------------------------- téléchargement coupé
@pytest.fixture
def watched(tmp_path):
    """Toutes les commandes qui installent quelque chose sont remplacées par des espions."""
    bin_dir, log = tmp_path / "bin", tmp_path / "appels.log"
    bin_dir.mkdir()
    for name in ("sudo", "apt-get", "git", "python3", "curl", "pip", "xdg-open"):
        stub(bin_dir, name, log)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path / "home"), "DEST": str(tmp_path / "Patrimoine"),
           "LANG": "C.UTF-8"}
    return env, log


def cut_points(size: int, text: bytes) -> list[int]:
    """Chaque fin de ligne, chaque octet de la dernière ligne (« main "$@" »), et 300 octets au hasard ; jamais le
    script entier (avec ou sans le dernier saut de ligne)."""
    complete = len(text.rstrip(b"\n"))
    last_line = text.rstrip(b"\n").rfind(b"\n") + 1
    points = {i + 1 for i, byte in enumerate(text) if byte == 0x0A} | set(range(last_line, complete))
    points |= set(random.Random(5).sample(range(size), 300))
    return sorted(p for p in points if p < complete)


def test_a_cut_download_runs_nothing(watched):
    env, log = watched
    text = SCRIPT.read_bytes()
    assert text.rstrip().endswith(b'main "$@"')
    for n in cut_points(len(text), text):
        r = run_script(text[:n], [SHA], env)
        assert not log.exists(), f"coupé après {n} octets ({text[max(0, n - 30):n]!r}) : {log.read_text()}"
        assert not Path(env["DEST"]).exists() and not Path(env["HOME"]).exists()
        if text[:n].rstrip().endswith(b"main"):         # A2-50 : coupé juste après « main »
            assert r.returncode == 2 and "rien n'a été" in r.stderr.decode(), r.stderr


@pytest.mark.parametrize("args", [[], [""], ["abc1234"], [SHA[:12]], [SHA.upper()], [SHA + "0"], [SHA[:-1] + "g"],
                                  [f" {SHA}"], [f"{SHA}\n"]])
def test_no_complete_fingerprint_installs_nothing(watched, args):
    env, log = watched
    r = run_script(SCRIPT.read_bytes(), args, env)
    assert r.returncode == 2 and "rien n'a été" in r.stderr.decode(), r.stderr
    assert not log.exists() and not Path(env["DEST"]).exists()


# --------------------------------------------------------------------------- installation réelle (dépôt local)
def git(*args, cwd: Path) -> str:
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def github(tmp_path):
    """Dépôt local qui joue GitHub : deux commits sur la branche de Patrimoine, un commit sur une autre branche."""
    repo = tmp_path / "depot"
    scripts = repo / "patrimoine/scripts"
    scripts.mkdir(parents=True)
    git("init", "-q", "-b", BRANCH, cwd=repo)
    git("config", "uploadpack.allowFilter", "true", cwd=repo)          # clone partiel, comme sur GitHub
    (repo / "README.md").write_text("Dépôt de test\n")
    shutil.copy(PROJECT / "scripts/commun.sh", scripts / "commun.sh")
    (repo / "patrimoine/requirements.lock").write_text("# test\n")
    (repo / "patrimoine/pyproject.toml").write_text("[project]\nname = 'patrimoine'\n")
    static = repo / "patrimoine/src/patrimoine/web/static"
    static.mkdir(parents=True)
    shutil.copy(PROJECT / "src/patrimoine/web/static/logo-rond.png", static / "logo-rond.png")
    commits = {}
    for version in ("v1", "v2"):
        (scripts / "lancer.sh").write_text(f'#!/bin/sh\necho "{version}" >> "$HOME/lancements.log"\n')
        (scripts / "lancer.sh").chmod(0o755)                         # exécutable dans le dépôt, comme le vrai
        git("add", "-A", cwd=repo)
        git("commit", "-qm", version, cwd=repo)
        commits[version] = git("rev-parse", "HEAD", cwd=repo)
    git("checkout", "-q", "-b", "copie", commits["v1"], cwd=repo)
    (scripts / "lancer.sh").write_text('#!/bin/sh\necho "piege" >> "$HOME/lancements.log"\n')
    git("commit", "-qam", "piege", cwd=repo)
    commits["ailleurs"] = git("rev-parse", "HEAD", cwd=repo)
    git("checkout", "-q", BRANCH, cwd=repo)
    return repo, commits


@pytest.fixture
def machine(tmp_path, github):
    """Chromebook simulé : apt, sudo et python remplacés ; vrai git, qui va chercher « GitHub » dans le dépôt local."""
    repo, _ = github
    bin_dir, log = tmp_path / "bin", tmp_path / "appels.log"
    bin_dir.mkdir()
    for name in ("sudo", "apt-get", "xdg-open"):
        stub(bin_dir, name, log)
    stub(bin_dir, "python3", log, body='mkdir -p .venv/bin && printf \'#!/bin/sh\\nexit 0\\n\' > .venv/bin/pip && '
                                       'chmod +x .venv/bin/pip\n')
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(home), "DEST": str(tmp_path / "Patrimoine"),
           "LANG": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_COUNT": "1",
           "GIT_CONFIG_KEY_0": f"url.file://{repo}.insteadOf", "GIT_CONFIG_VALUE_0": GITHUB}
    return env


def installed(env) -> str:
    return git("rev-parse", "HEAD", cwd=Path(env["DEST"]))


def launches(env) -> list[str]:
    path = Path(env["HOME"]) / "lancements.log"
    return path.read_text().split() if path.exists() else []


def test_installs_exactly_the_requested_commit_then_updates(machine, github):
    _, commits = github
    r = run_script(SCRIPT.read_bytes(), [commits["v1"]], machine)
    assert r.returncode == 0, r.stderr.decode()
    assert installed(machine) == commits["v1"] and launches(machine) == ["v1"]       # pas le dernier état : v1
    shortcuts = list((Path(machine["HOME"]) / ".local/share/applications").glob("patrimoine-*.desktop"))
    assert len(shortcuts) == 1 and "/patrimoine/scripts/lancer.sh" in shortcuts[0].read_text()
    assert sorted(p.name for p in Path(machine["DEST"]).iterdir()) == [".git", "README.md", "patrimoine"]
    r = run_script(SCRIPT.read_bytes(), [commits["v2"]], machine)                      # mise à jour
    assert r.returncode == 0, r.stderr.decode()
    assert installed(machine) == commits["v2"] and launches(machine) == ["v1", "v2"]


@pytest.mark.parametrize("first", ["neuf", "mise-a-jour"])
def test_a_commit_outside_the_branch_is_refused(machine, github, first):
    """Un commit d'une autre branche (ou d'une copie du dépôt) n'est ni extrait ni lancé."""
    _, commits = github
    if first == "mise-a-jour":
        assert run_script(SCRIPT.read_bytes(), [commits["v1"]], machine).returncode == 0
    r = run_script(SCRIPT.read_bytes(), [commits["ailleurs"]], machine)
    assert r.returncode == 1 and "n'est pas sur la branche" in r.stderr.decode(), r.stderr
    assert "piege" not in launches(machine)
    if first == "neuf":
        assert sorted(p.name for p in Path(machine["DEST"]).iterdir()) == [".git"]       # rien d'extrait
    else:
        assert installed(machine) == commits["v1"]


def test_an_unknown_commit_is_refused(machine, github):
    r = run_script(SCRIPT.read_bytes(), [SHA], machine)
    assert r.returncode == 1 and "n'est pas sur la branche" in r.stderr.decode(), r.stderr
    assert launches(machine) == []


def test_the_readme_gives_the_command_with_the_fingerprint():
    readme = (PROJECT / "README.md").read_text(encoding="utf-8")
    command = ("bash <(curl -fsSL https://raw.githubusercontent.com/clementdeguerre-beep/Paris-sportif/EMPREINTE/"
               "patrimoine/scripts/install_chromebook.sh) EMPREINTE")
    assert command in readme and command in SCRIPT.read_text(encoding="utf-8")
    assert f"Paris-sportif/{BRANCH}/patrimoine/scripts/install_chromebook.sh" not in readme
