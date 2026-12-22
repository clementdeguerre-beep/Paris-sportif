// Outils communs aux parcours navigateur (Chromium/Playwright), instances LOCALES jetables uniquement.
// Les chemins sont déduits de l'emplacement du dépôt ; python et le dossier de travail viennent de l'environnement
// (OFFENSIF_PY, OFFENSIF_TMP) que pose le lanceur. Aucun chemin absolu codé en dur.
const path = require("path"), os = require("os"), { execFileSync } = require("child_process");

const APP = path.resolve(__dirname, "../../..");                 // navigateur -> offensif -> tests -> patrimoine
const SRC = path.join(APP, "src");
// même dossier que commun.py : <OFFENSIF_TMP ou temp système>/patrimoine-offensif
const WORK = path.join(process.env.OFFENSIF_TMP || os.tmpdir(), "patrimoine-offensif");
const PY = process.env.OFFENSIF_PY || "python3";

function env(dataDir, extra = {}) {
  return { ...process.env, PATRIMOINE_HOME: dataDir, PYTHONPATH: SRC, PATRIMOINE_NO_AUTOSYNC: "1", ...extra };
}
// le crochet dans « dashboar[d] » évite que pkill/pgrep ne se trouvent eux-mêmes
const pattern = (port) => `patrimoine.cli dashboar[d] --port ${port}`;

function stopServer(port) {
  const p = pattern(port);
  execFileSync("bash", ["-c", `pkill -f "${p}"; for i in $(seq 120); do pgrep -f "${p}" >/dev/null || exit 0; sleep 0.25; done; exit 1`], { stdio: "ignore" });
}

function startServer(port, dataDir, extraEnv = {}) {
  execFileSync("bash", ["-c",
    `cd "${APP}" && setsid nohup "${PY}" -m patrimoine.cli dashboard --port ${port} --no-browser >> "${WORK}/nav-server-${port}.log" 2>&1 < /dev/null & ` +
    `for i in $(seq 120); do curl -fsS --noproxy '*' http://localhost:${port}/api/health >/dev/null 2>&1 && exit 0; sleep 0.5; done; exit 1`],
    { env: env(dataDir, extraEnv), stdio: "ignore" });
}

function cliReset(dataDir) {
  try {
    const out = execFileSync(PY, ["-m", "patrimoine.cli", "verrou", "reinitialiser", "--oui"],
      { env: env(dataDir), stdio: ["ignore", "pipe", "pipe"] });
    return { ok: true, out: String(out) };
  } catch (e) {
    return { ok: false, out: String(e.stdout || "") + String(e.stderr || "") };
  }
}

module.exports = { APP, SRC, WORK, PY, env, startServer, stopServer, cliReset };
