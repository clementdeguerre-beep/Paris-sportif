// Vrai retour de la banque (fausse banque locale) dans le navigateur, avec la version corrigée :
// 1. accord donné -> après déverrouillage, la fenêtre de rattachement s'ouvre ;
// 2. refus de la banque -> après déverrouillage, le refus est expliqué ;
// 3. la même adresse rouverte -> message fixe, rien d'autre.
const { chromium } = require("playwright");
const C = require("./commun");
const PORT = process.env.OFFENSIF_PORT || "8519";
const BASE = `http://localhost:${PORT}`;
const PIN = "482915";
const typePin = async (page, pin) => { for (const d of pin) await page.click(`#verrou .pad-key[data-key="${d}"]`); };
const waitUnlocked = (page) => page.waitForFunction(() => document.getElementById("verrou").hidden === true, null, { timeout: 15000 });
const results = [];
const check = (name, ok, extra = "") => results.push(`${ok ? "OK    " : "ÉCHEC "} ${name}${extra ? ` (${extra})` : ""}`);

async function api(path, token, body) {
  const r = await fetch(BASE + path, { method: body ? "POST" : "GET", headers: { "content-type": "application/json", authorization: `Bearer ${token}` }, body: body ? JSON.stringify(body) : undefined });
  return r.json();
}
async function newState(token) {
  const r = await api("/api/banques/connexion", token, { name: "Banque piégée", country: "FR" });
  return new URL(r.url).searchParams.get("state");
}

(async () => {
  const token = (await (await fetch(BASE + "/api/verrou/pin", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ pin: PIN }) })).json()).token;
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));

  // 1. accord donné
  const state = await newState(token);
  await page.goto(`${BASE}/api/banques/retour?code=code-ok&state=${state}`);
  check("adresse après le retour : numéro à usage unique seulement", /#\/comptes\?retour=[\w-]{16,}$/.test(page.url()), page.url().replace(BASE, ""));
  await page.waitForSelector("#verrou .pad-key");
  await typePin(page, PIN);
  await waitUnlocked(page);
  await page.waitForSelector("dialog[open]", { timeout: 8000 }).catch(() => {});
  const title = await page.evaluate(() => document.querySelector("dialog[open] h2, dialog[open] .modal-title")?.textContent || "");
  check("accord donné : la fenêtre de rattachement s'ouvre après le déverrouillage", title.includes("Banque piégée"), title);
  check("l'adresse est nettoyée", page.url().endsWith("#/comptes"), page.url().replace(BASE, ""));
  await page.keyboard.press("Escape");

  // 2. refus de la banque
  const state2 = await newState(token);
  await page.goto(`${BASE}/api/banques/retour?state=${state2}&error=access_denied&error_description=${encodeURIComponent("Annulé par le client")}`);
  await page.waitForSelector("#verrou .pad-key");
  await typePin(page, PIN);
  await waitUnlocked(page);
  await page.waitForTimeout(1200);
  const toast = await page.textContent("#toast");
  check("refus de la banque : expliqué après le déverrouillage, par un message fixe (jamais le texte reçu)",
    toast.includes("Autorisation refusée ou annulée") && !toast.includes("Annulé par le client"), toast);

  // 3. la même adresse rouverte (ou fabriquée) : message fixe
  await page.goto(`${BASE}/api/banques/retour?code=code-ok&state=${state}`);
  check("adresse déjà utilisée : message fixe", page.url().endsWith("#/comptes?retour=inconnu"), page.url().replace(BASE, ""));
  await page.waitForSelector("#verrou .pad-key");
  await typePin(page, PIN);
  await waitUnlocked(page);
  await page.waitForTimeout(1200);
  const toast2 = await page.textContent("#toast");
  check("adresse rouverte sans départ vers la banque : aucun message imposé", !toast2.includes("non reconnu"), toast2.slice(0, 60) || "aucun message");

  // 4. un vrai départ vers la banque, puis un retour qui ne correspond à rien : le message fixe l'explique
  await page.evaluate(() => noteBankTrip());
  await page.goto(`${BASE}/api/banques/retour?code=code-ok&state=${state}`);
  await page.waitForSelector("#verrou .pad-key");
  await typePin(page, PIN);
  await waitUnlocked(page);
  await page.waitForTimeout(1200);
  const toast3 = await page.textContent("#toast");
  check("après un vrai départ vers la banque : « retour non reconnu » expliqué", toast3.startsWith("Retour de la banque non reconnu"), toast3.slice(0, 60));
  check("aucune erreur JavaScript", errors.length === 0, errors.join(" / "));
  await page.screenshot({ path: `${C.WORK}/retour-shots/retour-inconnu.png` });
  await browser.close();
  console.log(results.join("\n"));
  console.log(`${results.filter((r) => r.startsWith("OK")).length}/${results.length} vérifications réussies`);
})().catch((e) => { console.error("ERREUR", e); process.exit(1); });
