// Les nouvelles protections restent utilisables dans l'interface (instance vierge, « mode confirmé » de 3 s) :
// 1. « Charger la démo » par-dessus des objectifs saisis à la main : confirmation DEMO, puis PIN, puis démo chargée ;
// 2. « Effacer la démo » : PIN redemandé, puis effacée ;
// 3. compte vide : supprimé sans PIN ; compte avec une opération : PIN redemandé, puis supprimé.
const { chromium } = require("playwright");
const C = require("./commun");
const PORT = process.env.OFFENSIF_PORT || "8521";
const BASE = `http://localhost:${PORT}`;
const PIN = "482915";
const results = [];
const check = (name, ok, extra = "") => results.push(`${ok ? "OK    " : "ÉCHEC "} ${name}${extra ? ` (${extra})` : ""}`);
const typePin = async (page, pin) => { for (const d of pin) await page.click(`#verrou .pad-key[data-key="${d}"]`); };

async function api(path, token, method = "GET", body) {
  const r = await fetch(BASE + path, { method, headers: { "content-type": "application/json", authorization: `Bearer ${token}` },
                                        body: body ? JSON.stringify(body) : undefined });
  return r.json();
}
const until = async (fn, ms = 10000) => { const end = Date.now() + ms; while (Date.now() < end) { if (await fn()) return true; await new Promise((r) => setTimeout(r, 250)); } return false; };
const pinAsked = (page) => page.waitForFunction(() => [...document.querySelectorAll("dialog[open] h2")].some((h) => h.textContent.includes("Confirme")), null, { timeout: 8000 }).then(() => true, () => false);
const submitDialog = (page) => page.click("dialog[open] button[type=submit]");

async function ensureUnlocked(page) {
  if (await page.locator("#verrou .pad-key").first().isVisible().catch(() => false)) {
    await typePin(page, PIN);
    await page.waitForFunction(() => document.getElementById("verrou").hidden === true, null, { timeout: 15000 });
  }
}

(async () => {
  const setup = await (await fetch(BASE + "/api/verrou/creer", { method: "POST", headers: { "content-type": "application/json" },
                                                                 body: JSON.stringify({ pin: PIN, confirmation: PIN }) })).json();
  const token = setup.token;
  await api("/api/goals", token, "POST", { name: "Apport", target: 30000 });
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto(BASE + "/#/reglages");
  await page.waitForSelector("#verrou .pad-key");
  await ensureUnlocked(page);

  // 1. démo par-dessus des objectifs saisis à la main
  await page.waitForSelector('[data-action="demo"]');
  await page.waitForTimeout(3500);                                    // la saisie du PIN n'est plus « récente »
  await page.click('[data-action="demo"]');
  const typed = await page.waitForSelector('dialog[open] input[name="typed"]', { timeout: 5000 }).then(() => true, () => false);
  check("démo sur des objectifs saisis à la main : confirmation DEMO demandée", typed);
  if (typed) { await page.fill('dialog[open] input[name="typed"]', "DEMO"); await submitDialog(page); }
  const asked1 = await pinAsked(page);
  check("puis le PIN est redemandé", asked1);
  if (asked1) await page.keyboard.type(PIN);
  check("puis la démo est chargée", await until(async () => (await api("/api/meta", token)).counts.accounts > 0));

  // 2. effacer la démo
  await page.goto(BASE + "/#/");
  await ensureUnlocked(page);
  await page.waitForSelector('[data-action="demo-clear"]', { timeout: 10000 });
  await page.waitForTimeout(3500);
  await page.click('[data-action="demo-clear"]');
  await submitDialog(page);
  const asked2 = await pinAsked(page);
  check("« Effacer la démo » : PIN redemandé", asked2);
  if (asked2) await page.keyboard.type(PIN);
  check("puis la démo est effacée", await until(async () => (await api("/api/meta", token)).counts.accounts === 0));

  // 3. suppression de comptes
  const full = (await api("/api/accounts", token, "POST", { name: "Livret perso", type: "epargne", balance: 1000 })).id;
  await api("/api/transactions", token, "POST", { account_id: full, date: new Date().toISOString().slice(0, 10), label: "Versement perso", amount: 50 });
  const empty = (await api("/api/accounts", token, "POST", { name: "Compte vide", type: "courant" })).id;
  await page.goto(BASE + "/#/reglages");
  await page.goto(BASE + "/#/comptes");
  await ensureUnlocked(page);
  await page.waitForSelector(`[data-action="delete-account"][data-id="${empty}"]`, { timeout: 10000 });
  await page.waitForTimeout(3500);
  await page.click(`[data-action="delete-account"][data-id="${empty}"]`);
  await submitDialog(page);
  const gone = await until(async () => (await api("/api/meta", token)).counts.accounts === 1, 5000);
  const askedEmpty = await page.evaluate(() => [...document.querySelectorAll("dialog[open] h2")].some((h) => h.textContent.includes("Confirme")));
  check("compte vide : supprimé sans redemander le PIN", gone && !askedEmpty);
  await page.waitForTimeout(1500);
  const buttons = await page.evaluate(() => [...document.querySelectorAll('[data-action="delete-account"]')].map((b) => b.dataset.id));
  results.push(`info   comptes : plein=${full} vide=${empty}, boutons visibles=${buttons.join(",")}, route=${page.url().replace(BASE, "")}`);
  await page.screenshot({ path: `${C.WORK}/ui-shots/comptes.png` });
  await page.waitForSelector(`[data-action="delete-account"][data-id="${full}"]`, { timeout: 10000 });
  await page.click(`[data-action="delete-account"][data-id="${full}"]`);
  await submitDialog(page);
  const asked3 = await pinAsked(page);
  check("compte avec une opération : PIN redemandé", asked3);
  if (asked3) await page.keyboard.type(PIN);
  check("puis le compte est supprimé", await until(async () => (await api("/api/meta", token)).counts.accounts === 0));
  const journal = await api("/api/verrou/journal", token).catch(() => null);
  if (journal) check("journal : démo effacée et compte supprimé tracés",
                     JSON.stringify(journal).includes("Données de démonstration effacées") && JSON.stringify(journal).includes("Compte supprimé avec son historique"));
  check("aucune erreur JavaScript", errors.length === 0, errors.join(" / "));
  await browser.close();
  console.log(results.join("\n"));
  console.log(`${results.filter((r) => r.startsWith("OK")).length}/${results.filter((r) => !r.startsWith("info")).length} vérifications réussies`);
})().catch((e) => { console.log(results.join("\n")); console.error("ERREUR", e.message.split("\n")[0]); process.exit(1); });
