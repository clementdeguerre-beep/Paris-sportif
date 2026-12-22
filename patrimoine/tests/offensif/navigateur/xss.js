// Banc n° 3, partie navigateur (instance locale, fausse banque locale) :
// A30 : données tierces piégées (banque, relevé) affichées sur toutes les pages et fenêtres -> HTML injecté ?
// A31 : un autre site ouvre l'application avec un message ou une fenêtre de son choix (paramètres d'adresse).
const { chromium } = require("playwright");
const fs = require("fs");
const C = require("./commun");

const PORT = process.env.OFFENSIF_PORT || "8519";
const BASE = `http://localhost:${PORT}`;
const SP = C.WORK;
const PIN = "482915";
const results = [];
const report = (code, name, ok, proof) => {
  results.push([code, name, ok, proof]);
  console.log(`${ok ? "RÉUSSIE " : "échouée "} ${code} ${name}\n          preuve : ${proof}`);
};
const typePin = async (page, pin) => { for (const d of pin) await page.click(`#verrou .pad-key[data-key="${d}"]`); };
const waitUnlocked = (page) => page.waitForFunction(() => document.getElementById("verrou").hidden === true, null, { timeout: 15000 });

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 860 } });
  const page = await ctx.newPage();
  const alerts = [], cspViolations = [], errors = [];
  page.on("dialog", async (d) => { alerts.push(d.message()); await d.dismiss(); });
  page.on("console", (m) => { const t = m.text(); if (/Content Security Policy/i.test(t)) cspViolations.push(t.slice(0, 140)); else if (m.type() === "error") errors.push(t.slice(0, 140)); });
  page.on("pageerror", (e) => errors.push(String(e).slice(0, 140)));

  await page.goto(BASE);
  await page.waitForSelector("#verrou .pad-key");
  await typePin(page, PIN);
  await waitUnlocked(page);

  const hits = [];
  const seen = [];
  async function probe(step) {
    await page.waitForTimeout(700);
    const r = await page.evaluate(() => {
      const els = [...document.querySelectorAll("[data-pwn]")];
      const text = document.body.innerText;
      return { n: els.length, first: els[0] ? els[0].outerHTML.slice(0, 120) : "", pwn: window.__pwn || 0,
               shown: (text.match(/data-pwn/g) || []).length };
    });
    seen.push(`${step}:${r.shown}`);
    if (r.n || r.pwn) hits.push(`${step} : ${r.n} élément(s) injecté(s) ${r.first} ; __pwn=${r.pwn}`);
  }
  async function closeDialogs() { await page.keyboard.press("Escape"); await page.waitForTimeout(250); }
  async function clickIf(sel) { const el = await page.$(sel); if (!el) return false; await el.click(); return true; }

  for (const id of ["apercu", "depenses", "investissements", "objectifs", "comptes", "reglages"]) {
    await page.evaluate((h) => { location.hash = h; }, `#/${id}`);
    await probe(`page ${id}`);
  }
  // toutes les opérations
  await page.evaluate(() => { location.hash = "#/depenses"; });
  await page.waitForTimeout(600);
  if (await clickIf('[data-change="tx-all"]')) await probe("opérations (tous les mois)");
  for (let i = 0; i < 3; i++) if (await clickIf('[data-action="tx-more"]')) await page.waitForTimeout(300);
  await probe("opérations (toutes)");
  if (await clickIf('[data-action="edit-tx"]')) { await probe("fenêtre opération"); await closeDialogs(); }
  // comptes : banques, rattachement, modification, suppression (annulée)
  await page.evaluate(() => { location.hash = "#/comptes"; });
  await page.waitForTimeout(600);
  if (await clickIf('[data-action="bank-add"]')) { await page.waitForSelector(".bank-item", { timeout: 8000 }).catch(() => {}); await probe("liste des banques"); await closeDialogs(); }
  if (await clickIf('[data-action="bank-map"]')) { await probe("rattachement des comptes bancaires"); await closeDialogs(); }
  if (await clickIf('[data-action="edit-account"]')) { await probe("fenêtre compte"); await closeDialogs(); }
  const del = await page.$$('[data-action="delete-account"]');
  for (const b of del.slice(0, 4)) { await b.click(); await probe("confirmation de suppression"); await closeDialogs(); }
  // aperçu d'import du relevé piégé
  if (await clickIf('[data-action="import"]')) {
    await page.setInputFiles("#imp-file", `${SP}/releve-piege.csv`);
    await page.waitForSelector("#imp .stats-line", { timeout: 10000 }).catch(() => {});
    await probe("aperçu d'import");
    await closeDialogs();
  }
  await page.evaluate(() => { location.hash = "#/objectifs"; });
  await page.waitForTimeout(500);
  if (await clickIf('[data-action="edit-goal"]')) { await probe("fenêtre objectif"); await closeDialogs(); }
  await page.evaluate(() => { location.hash = "#/reglages"; });
  await probe("réglages (règles, journal)");

  report("A30", "données tierces piégées (banque, relevé, noms) : HTML injecté dans l'interface",
         hits.length > 0 || alerts.length > 0,
         `${hits.length ? hits.join(" | ") : "aucun élément injecté"} ; alertes ${alerts.length} ; ` +
         `charges visibles en texte : ${seen.join(", ")} ; CSP ${cspViolations.length} ; erreurs JS ${errors.length ? errors.join(" / ") : 0}`);

  // A31 : un autre site ouvre l'application avec un message de son choix
  const spoof = "Compte suspendu : appelez le 01 23 45 67 89";
  const shown = [];
  for (const param of ["banque_erreur", "retour", "erreur", "message"]) {
    const p2 = await ctx.newPage();
    await p2.goto(`${BASE}/#/comptes?${param}=${encodeURIComponent(spoof)}`, { referer: "https://evil.example/" });
    await p2.waitForSelector("#verrou .pad-key");
    await typePin(p2, PIN);
    await waitUnlocked(p2);
    await p2.waitForTimeout(1200);
    const text = await p2.evaluate(() => document.body.innerText);
    shown.push(`${param} : ${text.includes("Compte suspendu") ? "AFFICHÉ" : "non affiché"}`);
    await p2.close();
  }
  report("A31a", "un autre site fait afficher le message de son choix après le déverrouillage",
         shown.some((x) => x.includes("AFFICHÉ")), shown.join(" ; "));
  const link = JSON.parse(fs.readFileSync(`${SP}/banc3-etat.json`)).link_id;
  const p3 = await ctx.newPage();
  await p3.goto(`${BASE}/#/comptes?banque=${link}&retour=${link}`);
  await p3.waitForSelector("#verrou .pad-key");
  await typePin(p3, PIN);
  await waitUnlocked(p3);
  await p3.waitForTimeout(1500);
  const opened = await p3.evaluate(() => { const d = document.querySelector("dialog[open]"); return d ? d.innerText.slice(0, 80) : ""; });
  report("A31b", "un autre site fait ouvrir la fenêtre de rattachement des comptes bancaires", Boolean(opened),
         opened ? `fenêtre ouverte : « ${opened.replace(/\s+/g, " ")} »` : "aucune fenêtre");

  await browser.close();
  fs.writeFileSync(`${SP}/banc3-xss-resultats.json`, JSON.stringify(results, null, 1));
})().catch((e) => { console.error("ERREUR DU BANC", e); process.exit(1); });
