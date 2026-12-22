// Banc n° 5, partie navigateur : une sauvegarde piégée (catégories contenant du HTML) a été restaurée par
// banc5.py prep. Le HTML arrive-t-il dans la page ? Le code injecté s'exécute-t-il (ou la CSP le bloque-t-elle) ?
const { chromium } = require("playwright");
const C = require("./commun");

const BASE = process.argv[2] || "http://localhost:8524";
const PIN = "482915";
const typePin = async (page, pin) => { for (const d of pin) await page.click(`#verrou .pad-key[data-key="${d}"]`); };

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 860 } });
  const page = await ctx.newPage();
  const csp = [], errors = [];
  page.on("console", (m) => { const t = m.text(); if (/Content Security Policy/i.test(t)) csp.push(t.slice(0, 150)); else if (m.type() === "error") errors.push(t.slice(0, 120)); });
  page.on("pageerror", (e) => errors.push(String(e).slice(0, 120)));
  await page.goto(BASE);
  await page.waitForSelector("#verrou .pad-key");
  await typePin(page, PIN);
  await page.waitForFunction(() => document.getElementById("verrou").hidden === true, null, { timeout: 15000 });
  const found = [];
  for (const id of ["apercu", "depenses", "reglages", "comptes"]) {
    await page.evaluate((h) => { location.hash = h; }, `#/${id}`);
    await page.waitForTimeout(1200);
    const r = await page.evaluate(() => ({ n: document.querySelectorAll("[data-pwn]").length,
      tags: [...document.querySelectorAll("[data-pwn]")].map((e) => e.tagName).join(","), pwn: window.__pwn || 0 }));
    if (r.n || r.pwn) found.push(`${id} : ${r.n} élément(s) injecté(s) [${r.tags}], code exécuté=${r.pwn}`);
  }
  await page.evaluate(() => { location.hash = "#/depenses"; });
  await page.waitForTimeout(1000);
  await page.screenshot({ path: `${C.WORK}/xss-shots/sauvegarde-depenses.png` });
  const ran = await page.evaluate(() => window.__pwn || 0);
  console.log(`${found.length ? "RÉUSSIE " : "échouée "} G1-nav HTML de la sauvegarde piégée inséré dans la page`);
  console.log(`          preuve : ${found.join(" ; ") || "aucun élément [data-pwn] dans le DOM"}`);
  console.log(`${ran ? "RÉUSSIE " : "échouée "} G1-js code injecté exécuté (onerror)`);
  console.log(`          preuve : window.__pwn=${ran} ; violations CSP signalées : ${csp.length} ${csp[0] ? "(" + csp[0] + ")" : ""}`);
  if (errors.length) console.log(`          erreurs de page : ${errors.slice(0, 3).join(" | ")}`);
  await browser.close();
})();
