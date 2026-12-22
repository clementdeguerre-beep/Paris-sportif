// Cadenas (https://localhost) de bout en bout dans Chromium : activation dans Réglages, téléchargement, import
// (base de certificats du navigateur), bascule automatique, biométrie en https, retour de banque par l'adresse http,
// navigateur qui n'a rien importé, bouton « Vérifier », désactivation.
const { chromium } = require("playwright");
const { execFileSync } = require("child_process");
const fs = require("fs"), path = require("path");
const C = require("./commun");

const PORT = process.env.OFFENSIF_PORT || "8518";
const HTTP = `http://localhost:${PORT}`, HTTPS = `https://localhost:${PORT}`;
const SP = C.WORK;
const DATA = `${SP}/https-e2e-data`, SHOTS = `${SP}/https-shots`;
const PIN = "482915";
const results = [], consoleErrors = [];
const check = (name, ok, extra = "") => results.push(`${ok ? "OK    " : "ÉCHEC "} ${name}${extra ? ` (${extra})` : ""}`);

const env0 = { ...process.env };
for (const k of Object.keys(env0)) if (/_proxy$/i.test(k)) delete env0[k];
function nssHome(name, certs = []) {
  const home = path.join(SP, name), db = path.join(home, ".local/share/pki/nssdb");
  fs.rmSync(home, { recursive: true, force: true });
  fs.mkdirSync(db, { recursive: true });
  execFileSync("certutil", ["-d", `sql:${db}`, "-N", "--empty-password"]);
  for (const [nick, file] of certs) execFileSync("certutil", ["-d", `sql:${db}`, "-A", "-t", "C,,", "-n", nick, "-i", file]);
  return home;
}
async function browserFor(home) {
  return chromium.launch({ env: { ...env0, HOME: home }, args: ["--no-proxy-server"] });
}
async function newPage(browser, { authenticator = false } = {}) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2, acceptDownloads: true });
  const page = await ctx.newPage();
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(`${page.url()} : ${m.text()}`); });
  page.on("pageerror", (e) => consoleErrors.push(String(e)));
  const cdp = await ctx.newCDPSession(page);
  await cdp.send("Network.enable");
  const docs = [];
  cdp.on("Network.responseReceived", (e) => { if (e.type === "Document") docs.push({ url: e.response.url, state: e.response.securityState }); });
  if (authenticator) {
    await cdp.send("WebAuthn.enable");
    await cdp.send("WebAuthn.addVirtualAuthenticator", { options: { protocol: "ctap2", transport: "internal", hasResidentKey: true,
      hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });
  }
  return { ctx, page, cdp, docs };
}
const typePin = async (page, pin) => { for (const d of pin) await page.click(`#verrou .pad-key[data-key="${d}"]`); };
const waitUnlocked = (page) => page.waitForFunction(() => document.getElementById("verrou").hidden === true, null, { timeout: 15000 });
const waitPad = (page) => page.waitForSelector("#verrou .pad-key", { timeout: 15000 });
const toastText = (page) => page.textContent("#toast");
const waitToast = (page, text) => page.waitForFunction((t) => document.getElementById("toast").textContent.includes(t), text, { timeout: 10000 });
async function settings(page) {
  await page.evaluate(() => { location.hash = "#/reglages"; });
  await page.waitForSelector("#cadenas", { timeout: 15000 });
}
async function unlockWithPin(page) { await waitPad(page); await typePin(page, PIN); await waitUnlocked(page); }

(async () => {
  fs.rmSync(SHOTS, { recursive: true, force: true }); fs.mkdirSync(SHOTS, { recursive: true });
  const homeU = nssHome("https-home-sans");            // n'importera rien
  // ------------------------------------------------------------------ 1. activation, navigateur sans le certificat
  let b = await browserFor(homeU);
  let { page, docs } = await newPage(b);
  await page.goto(HTTP);
  await page.waitForSelector("#verrou h1");
  await typePin(page, PIN);
  await page.waitForFunction(() => document.querySelector("#verrou h1").textContent.includes("Confirme"));
  await typePin(page, PIN);
  await page.waitForSelector(".secours-code");
  await page.check('[data-v="noted"]');
  await page.click('[data-v="next"]');
  await page.click('[data-v="skip"], [data-v="go"]');
  await waitUnlocked(page);
  check("premier lancement en http (sans certificat) : rien ne change", page.url().startsWith(HTTP));
  await settings(page);
  check("Réglages : carte « Connexion sécurisée », adresse en http", (await page.textContent("#cadenas")).includes("Adresse en http"));
  await page.locator("#cadenas").screenshot({ path: `${SHOTS}/1-carte-avant.png` });
  await page.click('[data-action="https-on"]');
  await page.waitForSelector('[data-action="https-download"]');
  check("« Activer le cadenas » : certificat créé, étapes affichées", (await page.textContent("#cadenas")).includes("Installé par vous"));
  await page.locator("#cadenas").screenshot({ path: `${SHOTS}/2-carte-etapes.png` });
  const [dl] = await Promise.all([page.waitForEvent("download"), page.click('[data-action="https-download"]')]);
  const saved = path.join(SP, "https-telecharge.crt");
  await dl.saveAs(saved);
  const onDisk = fs.readFileSync(path.join(DATA, "https/autorite.crt"));
  check("téléchargement : Patrimoine-certificat.crt = l'autorité du serveur, sans clé", dl.suggestedFilename() === "Patrimoine-certificat.crt"
    && fs.readFileSync(saved).equals(onDisk) && !onDisk.includes("PRIVATE"), dl.suggestedFilename());
  await page.click('[data-action="https-check"]');
  await waitToast(page, "ne reconnaît pas encore");
  check("« Vérifier » avant l'import : message, la page reste en http", page.url().startsWith(HTTP));
  const st = await page.evaluate(async () => (await fetch("/api/verrou")).json());
  check("l'état public annonce le cadenas", st.https === true);
  await b.close();

  // ------------------------------------------------------------------ 2. navigateur qui a importé le certificat
  const homeT = nssHome("https-home-avec", [["Patrimoine", saved]]);
  b = await browserFor(homeT);
  ({ page, docs } = await newPage(b, { authenticator: true }));
  await page.goto(HTTP);
  await page.waitForURL(`${HTTPS}/**`, { timeout: 10000 });
  await waitPad(page);
  check("adresse http ouverte : bascule toute seule en https", page.url().startsWith(HTTPS), page.url());
  check("page https : état de sécurité « secure » (cadenas)", docs.some((d) => d.url.startsWith(HTTPS) && d.state === "secure"), JSON.stringify(docs.map((d) => d.state)));
  await page.screenshot({ path: `${SHOTS}/3-verrou-en-https.png` });
  await unlockWithPin(page);
  await settings(page);
  check("Réglages en https : « Cadenas actif »", (await page.textContent("#cadenas")).includes("Cadenas actif"));
  await page.locator("#cadenas").screenshot({ path: `${SHOTS}/4-carte-active.png` });
  await page.click('[data-action="bio-add"]');
  await waitToast(page, "Biométrie activée");
  check("biométrie inscrite en https", true);
  await page.click(".nav-lock");
  await page.waitForFunction(() => !document.getElementById("verrou").hidden, null, { timeout: 10000 });
  const auto = await page.waitForFunction(() => document.getElementById("verrou").hidden === true, null, { timeout: 8000 }).then(() => true).catch(() => false);
  if (!auto) { await page.click('#verrou [data-v="bio"], #verrou .pad-key[data-key="bio"]'); await waitUnlocked(page); }
  check("déverrouillage par la biométrie en https", page.url().startsWith(HTTPS));

  // la suite se déverrouille au PIN (la biométrie, préférée depuis l'inscription, se lancerait toute seule)
  await page.evaluate(async () => Verrou.setStatus(await api("/api/verrou/reglages", { method: "PUT", body: { preferred: "pin" } })));
  // retour de la banque par l'adresse http déclarée chez Enable Banking
  await page.evaluate(() => noteBankTrip());
  await page.goto(`${HTTP}/api/banques/retour?code=abc&state=inconnu`);
  await page.waitForURL(`${HTTPS}/**`, { timeout: 10000 });
  check("retour de banque en http : arrive en https, adresse gardée", page.url() === `${HTTPS}/#/comptes?retour=inconnu`, page.url());
  await unlockWithPin(page);
  await waitToast(page, "Retour de la banque non reconnu");
  check("retour de banque : repère du départ retrouvé, message affiché", (await toastText(page)).includes("non reconnu"));

  // bouton « Vérifier » quand la bascule automatique n'a pas eu lieu (sonde coupée une fois)
  const p2 = await page.context().newPage();
  await p2.route(`${HTTPS}/api/https/sonde`, (route) => route.abort(), { times: 1 });
  await p2.goto(`${HTTP}/#/reglages`);
  await unlockWithPin(p2);
  await p2.waitForSelector('[data-action="https-check"]', { timeout: 15000 });
  check("sonde ratée : la page reste en http, étapes proposées", p2.url().startsWith(HTTP));
  await p2.click('[data-action="https-check"]');
  await p2.waitForURL(`${HTTPS}/**`, { timeout: 10000 });
  await waitPad(p2);
  check("« Vérifier » : rouvre en https avec un message", (await p2.textContent("#verrou")).includes("Connexion sécurisée (https) activée"), (await p2.textContent("#verrou .verrou-sub").catch(() => "")).trim());
  await unlockWithPin(p2);
  await p2.waitForSelector("#cadenas", { timeout: 15000 });
  check("après « Vérifier » : adresse nettoyée, cadenas actif", !p2.url().includes("cadenas=1") && (await p2.textContent("#cadenas")).includes("Cadenas actif"), p2.url());
  await p2.close();

  // ------------------------------------------------------------------ 3. navigateur qui n'a rien importé, cadenas actif
  const b2 = await browserFor(homeU);
  const other = await newPage(b2);
  await other.page.goto(HTTP);
  await waitPad(other.page);
  await other.page.waitForTimeout(1500);
  check("navigateur sans le certificat : reste en http, sans avertissement", other.page.url().startsWith(HTTP) && other.docs.every((d) => d.url.startsWith(HTTP)));
  await unlockWithPin(other.page);
  check("… et s'ouvre normalement", await other.page.isVisible("#main"));
  await b2.close();

  // ------------------------------------------------------------------ 4. désactivation (depuis https)
  await settings(page);
  await page.click('[data-action="https-off"]');
  await page.click("dialog[open] button[type=submit]");
  await page.waitForURL(`${HTTP}/**`, { timeout: 10000 });
  await unlockWithPin(page);
  await page.waitForSelector("#cadenas", { timeout: 15000 });
  check("désactivé : retour en http, plus de bascule", page.url().startsWith(HTTP) && (await page.textContent("#cadenas")).includes("Adresse en http"));
  check("désactivé : fichiers du certificat supprimés", !fs.existsSync(path.join(DATA, "https")));
  await b.close();

  const unexpected = consoleErrors.filter((e) => !/ERR_CERT_AUTHORITY_INVALID|ERR_FAILED|api\/https\/sonde|Failed to load resource: the server responded with a status of 401/.test(e));
  check("aucune erreur inattendue dans la console", unexpected.length === 0, unexpected.slice(0, 3).join(" | "));
  console.log(results.join("\n"));
  const fails = results.filter((r) => r.startsWith("ÉCHEC")).length;
  console.log(`${results.length - fails}/${results.length} vérifications réussies`);
  if (consoleErrors.length) console.log("console (attendues ou non) :\n  " + consoleErrors.slice(0, 8).join("\n  "));
  process.exit(fails ? 1 : 0);
})().catch((e) => { console.log(results.join("\n")); console.error(e); process.exit(2); });
