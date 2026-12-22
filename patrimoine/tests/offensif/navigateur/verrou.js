// Parcours complet du verrouillage dans un vrai navigateur (Chromium), avec un authentificateur biométrique virtuel.
const { chromium } = require("playwright");
const C = require("./commun");

const PORT = process.env.OFFENSIF_PORT || "8517";
const BASE = `http://localhost:${PORT}`;
const DATA = `${C.WORK}/verrou-data`;              // données jetables de cette instance de test
const SHOTS = `${C.WORK}/verrou-shots`;
const PIN = "482915", PIN2 = "385027", PIN3 = "739264", WRONG = "590271";
const results = [];
const consoleErrors = [];
function check(name, ok, extra = "") {
  results.push(`${ok ? "OK    " : "ÉCHEC "} ${name}${extra ? ` (${extra})` : ""}`);
}
function cliReset() {
  // { ok, out } : la commande refuse (code ≠ 0) tant que l'application tient le coffre ouvert
  return C.cliReset(DATA);
}
function stopServer() {
  C.stopServer(PORT);
}
function startServer() {
  C.startServer(PORT, DATA, { PATRIMOINE_CONFIRM_TTL: "3" });
}
async function newPage(browser, { authenticator = false, prf = true, clock = false, scale = 2 } = {}) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 860 }, deviceScaleFactor: scale, acceptDownloads: true });
  const page = await ctx.newPage();
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("pageerror", (e) => consoleErrors.push(String(e)));
  let cdp = null, authenticatorId = null;
  if (authenticator) {
    cdp = await ctx.newCDPSession(page);
    await cdp.send("WebAuthn.enable");
    ({ authenticatorId } = await cdp.send("WebAuthn.addVirtualAuthenticator", { options: {
      protocol: "ctap2", ctap2Version: "ctap2_1", transport: "internal", hasResidentKey: true, hasUserVerification: true,
      isUserVerified: true, automaticPresenceSimulation: true, hasPrf: prf } }));
  }
  if (clock) await page.clock.install();
  return { ctx, page, cdp, authenticatorId };
}
const typePin = async (page, pin) => { for (const d of pin) await page.click(`#verrou .pad-key[data-key="${d}"]`); };
const msg = (page) => page.textContent("#verrou .pad-msg");
const waitMsg = (page, text) => page.waitForFunction((t) => (document.querySelector("#verrou .pad-msg, #verrou [data-v=msg]")?.textContent || "").includes(t), text, { timeout: 10000 });
const waitUnlocked = (page) => page.waitForFunction(() => document.getElementById("verrou").hidden === true, null, { timeout: 15000 });
const waitLocked = (page) => page.waitForFunction(() => !document.getElementById("verrou").hidden && document.querySelector("#verrou .pad, #verrou [data-v=rec]"), null, { timeout: 15000 });
const setVisibility = (page, state) => page.evaluate((s) => {
  Object.defineProperty(document, "visibilityState", { value: s, configurable: true });
  Object.defineProperty(document, "hidden", { value: s === "hidden", configurable: true });
  document.dispatchEvent(new Event("visibilitychange"));
}, state);

(async () => {
  const browser = await chromium.launch();
  try {
    // ------------------------------------------------------------------ 1. premier lancement + biométrie
    const { page, cdp, authenticatorId } = await newPage(browser, { authenticator: true });
    await page.goto(BASE);
    await page.waitForSelector("#verrou h1");
    check("premier lancement : création du PIN demandée", (await page.textContent("#verrou h1")).includes("Protège"));
    check("interface inaccessible avant le PIN", await page.evaluate(() => document.querySelector(".app").inert && getComputedStyle(document.querySelector(".app")).visibility === "hidden"));
    await typePin(page, "123456");
    await waitMsg(page, "suite");
    check("PIN trop simple (123456) refusé", true);
    await typePin(page, "150389");
    await waitMsg(page, "date");
    check("PIN en forme de date (150389) refusé", true);
    await page.screenshot({ path: `${SHOTS}/1-creation-pin-refuse.png` });
    await typePin(page, PIN);
    await page.waitForFunction(() => document.querySelector("#verrou h1").textContent.includes("Confirme"));
    await typePin(page, "482916");
    await waitMsg(page, "correspondent");
    check("confirmation différente : retour au choix", (await page.textContent("#verrou h1")).includes("Protège"));
    await page.keyboard.type(PIN);                                   // saisie au clavier
    await page.waitForFunction(() => document.querySelector("#verrou h1").textContent.includes("Confirme"));
    await page.keyboard.type(PIN);
    await page.waitForSelector(".secours-code");
    const recovery = (await page.textContent(".secours-code")).trim();
    check("code de secours affiché une fois", /^[A-Z2-9]{4}(-[A-Z2-9]{4}){3}$/.test(recovery));
    check("« Continuer » bloqué tant que le code n'est pas noté", await page.isDisabled('[data-v="next"]'));
    await page.screenshot({ path: `${SHOTS}/2-code-de-secours.png` });
    await page.check('[data-v="noted"]');
    await page.click('[data-v="next"]');
    await page.waitForSelector('[data-v="enroll"]');
    check("biométrie proposée (capteur détecté)", (await page.textContent('[data-v="enroll"]')).includes("Activer"));
    await page.screenshot({ path: `${SHOTS}/3-biometrie-proposee.png` });
    await page.click('[data-v="enroll"]');
    await waitUnlocked(page);
    check("biométrie enregistrée puis application ouverte", await page.isVisible("#main"));
    await page.evaluate(async () => { await api("/api/demo", { method: "POST", body: {} }); await refresh(); });
    await page.waitForSelector(".hero-value");
    await page.screenshot({ path: `${SHOTS}/4-application-ouverte.png` });
    // préférence PIN pour tester le pavé sans déclenchement automatique de la biométrie
    await page.evaluate(async () => Verrou.setStatus(await api("/api/verrou/reglages", { method: "PUT", body: { preferred: "pin" } })));

    // ------------------------------------------------------------------ 2. verrouiller / mauvais PIN / bon PIN
    const oldHeader = await page.evaluate(() => Verrou.authHeader());
    await page.click(".nav-lock");
    await waitLocked(page);
    check("bouton Verrouiller : écran de verrouillage", (await page.textContent("#verrou h1")).includes("verrouillé"));
    check("verrouillage : page rechargée, rien de personnel en mémoire ni à l'écran", await page.evaluate(() => !document.querySelector(".hero-value") && document.getElementById("nav").innerHTML === "" && typeof state === "object" && state.meta === null));
    await page.waitForTimeout(300);
    const oldStatus = await page.evaluate(async (h) => (await fetch("/api/overview", { headers: h })).status, oldHeader);
    check("verrouillage : ancien jeton refusé par le serveur", oldStatus === 401, String(oldStatus));
    await typePin(page, WRONG);
    await waitMsg(page, "incorrect");
    check("mauvais PIN : message (encore 1 essai avant l'attente)", (await msg(page)).includes("Encore 1 essai"), (await msg(page)).trim());
    check("mauvais PIN : saisie effacée", await page.evaluate(() => document.querySelectorAll("#verrou .pad-dots span.on").length === 0));
    await page.waitForTimeout(450);
    await page.screenshot({ path: `${SHOTS}/5-mauvais-pin.png` });
    await typePin(page, PIN);
    await waitUnlocked(page);
    await page.waitForSelector(".hero-value", { timeout: 10000 }).catch(() => {});
    check("bon PIN : déverrouillé", await page.isVisible(".hero-value"));
    await page.waitForFunction(() => document.getElementById("toast").textContent.includes("essai raté"), null, { timeout: 5000 }).catch(() => {});
    check("alerte : essai raté depuis la dernière ouverture", (await page.textContent("#toast")).includes("1 essai raté"));

    // ------------------------------------------------------------------ 3. arrière-plan
    await setVisibility(page, "hidden");
    await waitLocked(page);
    check("onglet en arrière-plan : verrouillé", (await page.textContent("#verrou .verrou-sub")).includes("quitté"));
    await setVisibility(page, "visible");

    // ------------------------------------------------------------------ 3b. écran de confidentialité (délai d'arrière-plan d'1 min)
    await typePin(page, PIN);
    await waitUnlocked(page);
    await page.evaluate(async () => Verrou.setStatus(await api("/api/verrou/reglages", { method: "PUT", body: { background_seconds: 60 } })));
    await setVisibility(page, "hidden");
    const hiddenState = await page.evaluate(() => ({ prive: document.body.classList.contains("prive"),
      app: getComputedStyle(document.querySelector(".app")).visibility, locked: !document.getElementById("verrou").hidden }));
    check("onglet masqué (délai 1 min) : contenu caché aussitôt, pas encore verrouillé", hiddenState.prive && hiddenState.app === "hidden" && !hiddenState.locked, JSON.stringify(hiddenState));
    await page.screenshot({ path: `${SHOTS}/3b-ecran-confidentialite.png` });
    await setVisibility(page, "visible");
    const shownState = await page.evaluate(() => ({ prive: document.body.classList.contains("prive"),
      app: getComputedStyle(document.querySelector(".app")).visibility, locked: !document.getElementById("verrou").hidden }));
    check("retour sur l'onglet avant le délai : contenu de nouveau visible", !shownState.prive && shownState.app === "visible" && !shownState.locked, JSON.stringify(shownState));
    await page.evaluate(async () => Verrou.setStatus(await api("/api/verrou/reglages", { method: "PUT", body: { background_seconds: 0 } })));
    await page.click(".nav-lock");
    await waitLocked(page);

    // ------------------------------------------------------------------ 4. biométrie : acceptée, refusée
    await page.click('#verrou [data-v="bio"]');
    await waitUnlocked(page);
    check("biométrie acceptée : déverrouillé", true);
    const keys = await page.evaluate(async () => api("/api/verrou/biometrie"));
    check("biométrie PRF : l'appareil ouvre aussi les données après un redémarrage", keys.length === 1 && keys[0].opens_data === true, JSON.stringify(keys));

    // ------------------------------------------------------------------ 5. préférence biométrie : proposée d'elle-même
    await page.evaluate(async () => Verrou.setStatus(await api("/api/verrou/reglages", { method: "PUT", body: { preferred: "biometrie" } })));
    await page.reload();
    await waitUnlocked(page).catch(() => {});
    const autoBio = await page.evaluate(() => document.getElementById("verrou").hidden);
    const autoInfo = autoBio ? "" : JSON.stringify(await page.evaluate(() => ({ msg: document.querySelector("#verrou .pad-msg")?.textContent,
      sub: document.querySelector("#verrou .verrou-sub")?.textContent, focus: document.hasFocus(), vis: document.visibilityState, st: Verrou.status() })));
    check("rechargement de la page : verrouillé puis biométrie proposée d'elle-même", autoBio, autoInfo);
    if (!autoBio) { await typePin(page, PIN); await waitUnlocked(page); }
    await page.evaluate(async () => Verrou.setStatus(await api("/api/verrou/reglages", { method: "PUT", body: { preferred: "pin" } })));

    // ------------------------------------------------------------------ 6. reprise du collage de l'adresse de la banque
    await page.evaluate(async () => { state.bank = await api("/api/banques"); openBankAdd(null, { bank: "Revolut", url: "https://banque.example/autoriser" }); });
    await page.waitForSelector('dialog [name="pasted"]');
    await setVisibility(page, "hidden");
    await waitLocked(page);
    const dlgInfo = await page.$$eval("dialog", (d) => d.map((x) => `${x.open}:${x.parentElement && x.parentElement.id}:${x.textContent.slice(0, 60)}`));
    await setVisibility(page, "visible");
    check("départ vers la banque : fenêtre fermée au verrouillage", dlgInfo.length === 0, dlgInfo.join(" | "));
    await page.waitForTimeout(1500);
    const still = await page.evaluate(() => ({ locked: !document.getElementById("verrou").hidden, dialogs: document.querySelectorAll("dialog").length, pref: Verrou.status() && Verrou.status().preferred }));
    check("retour sur l'onglet : reste verrouillé tant que le PIN n'est pas tapé", still.locked && still.dialogs === 0, JSON.stringify(still));
    await typePin(page, PIN);
    await waitUnlocked(page);
    await page.waitForSelector('dialog [name="pasted"]', { timeout: 5000 }).catch(() => {});
    check("retour de la banque : l'étape « colle l'adresse » revient après déverrouillage", (await page.$$('dialog [name="pasted"]')).length === 1);
    await page.evaluate(() => document.querySelector("dialog").close());

    // ------------------------------------------------------------------ 7. réglages : carte, export, changement de PIN
    await page.evaluate(() => { location.hash = "#/reglages"; });
    await page.waitForSelector("#securite");
    check("réglages : carte Verrouillage", (await page.textContent("#securite")).includes("Code PIN actif"));
    await page.locator("#securite").screenshot({ path: `${SHOTS}/7-reglages-verrouillage.png` });
    await page.waitForTimeout(3500);                          // au-delà de la fenêtre de confirmation (3 s pour ce test)
    const downloadPromise = page.waitForEvent("download", { timeout: 30000 });
    await page.click('[data-action="export"]');
    await page.waitForFunction(() => (document.querySelector("dialog h2")?.textContent || "").includes("Confirme"), null, { timeout: 10000 });
    check("action sensible après 3 s : code PIN redemandé", true);
    await page.screenshot({ path: `${SHOTS}/12-confirmation.png` });
    await page.keyboard.type(WRONG);
    await page.waitForFunction(() => (document.querySelector("dialog .pad-msg")?.textContent || "").includes("incorrect"));
    check("confirmation : mauvais PIN refusé", true);
    await page.keyboard.type(PIN);
    const download = await downloadPromise;
    check("export de sauvegarde après confirmation", /patrimoine-sauvegarde-.*\.json/.test(download.suggestedFilename()), download.suggestedFilename());
    await page.waitForSelector("#securite .journal");
    check("journal de sécurité affiché", (await page.textContent("#securite .journal")).includes("Code PIN incorrect"));
    await page.click('[data-action="pin-change"]');
    await page.waitForSelector("dialog .pad");
    await page.keyboard.type(WRONG);
    await page.waitForFunction(() => document.querySelector("dialog [data-step]").textContent.includes("nouveau"));
    await page.keyboard.type(PIN2);
    await page.waitForFunction(() => document.querySelector("dialog [data-step]").textContent.includes("Confirme"));
    await page.keyboard.type(PIN2);
    await page.waitForFunction(() => document.querySelector("dialog .pad-msg").textContent.includes("incorrect"));
    check("changement de PIN : code actuel faux refusé", true);
    await page.screenshot({ path: `${SHOTS}/8-changer-pin.png` });
    await page.keyboard.type(PIN);
    await page.waitForFunction(() => document.querySelector("dialog [data-step]").textContent.includes("nouveau"));
    await page.keyboard.type(PIN2);
    await page.waitForFunction(() => document.querySelector("dialog [data-step]").textContent.includes("Confirme"));
    await page.keyboard.type(PIN2);
    await page.waitForFunction(() => !document.querySelector("dialog"), null, { timeout: 10000 });
    check("changement de PIN : enregistré", (await page.textContent("#toast")).includes("modifié"));

    // ------------------------------------------------------------------ 8. blocage après 5 échecs, code de secours
    await page.click(".nav-lock");
    await waitLocked(page);
    for (let i = 0; i < 3; i++) { await typePin(page, WRONG); await page.waitForTimeout(250); }
    await page.waitForFunction(() => document.querySelector("#verrou .pad-wait").textContent.includes("Prochain essai"));
    check("3e erreur : attente de 30 s avec compte à rebours, pavé désactivé", await page.isDisabled('#verrou .pad-key[data-key="1"]'),
      (await page.textContent("#verrou .pad-msg")).trim());
    await page.screenshot({ path: `${SHOTS}/9-attente-3e-erreur.png` });
    await page.click('#verrou [data-v="forgot"]');
    await page.fill("#verrou .secours-input", "AAAA-BBBB-CCCC-DDDD");
    await page.click('#verrou .verrou-form button');
    await waitMsg(page, "incorrect");
    check("code de secours faux refusé", true);
    await page.fill("#verrou .secours-input", recovery.toLowerCase());
    await page.click('#verrou .verrou-form button');
    await page.waitForFunction(() => document.querySelector("#verrou h1").textContent.includes("nouveau code PIN"));
    check("code de secours accepté : nouveau PIN demandé", true);
    await typePin(page, PIN3);
    await page.waitForFunction(() => document.querySelector("#verrou h1").textContent.includes("Confirme"));
    await typePin(page, PIN3);
    await page.waitForSelector(".secours-code");
    const recovery2 = (await page.textContent(".secours-code")).trim();
    check("après usage, un nouveau code de secours est donné", recovery2 !== recovery && /^[A-Z2-9]{4}(-[A-Z2-9]{4}){3}$/.test(recovery2));
    await page.check('[data-v="noted"]');
    await page.click('[data-v="next"]');
    await waitUnlocked(page);
    check("code de secours : application ouverte", true);

    // ------------------------------------------------------------------ 8b. « Verrouiller » ferme aussi les autres onglets
    const tab2 = await page.context().newPage();
    tab2.on("pageerror", (e) => consoleErrors.push(String(e)));
    await tab2.goto(BASE);
    await waitLocked(tab2);
    for (const d of PIN3) await tab2.click(`#verrou .pad-key[data-key="${d}"]`);
    await waitUnlocked(tab2);
    await page.bringToFront();
    await page.click(".nav-lock");
    await waitLocked(page);
    await tab2.bringToFront();
    await tab2.waitForFunction(() => !document.getElementById("verrou").hidden, null, { timeout: 25000 }).catch(() => {});
    check("« Verrouiller » dans un onglet verrouille aussi l'autre", await tab2.evaluate(() => !document.getElementById("verrou").hidden));
    await tab2.close();
    await page.bringToFront();
    await typePin(page, PIN3);
    await waitUnlocked(page);

    // ------------------------------------------------------------------ 8c. XSS : libellés bancaires et noms piégés
    const pageAlerts = [];
    page.on("dialog", async (dlg) => { pageAlerts.push(dlg.message()); await dlg.dismiss(); });
    await page.evaluate(async () => {
      const csv = "Date;Libellé;Montant\n01/11/2026;<img src=x data-xss=1 onerror=alert(1)>;-12,30\n"
        + "02/11/2026;x\"><svg data-xss=2 onload=alert(2)>;-5,00\n03/11/2026;javascript:alert(3) <script>alert(3)</script>;15,00\n";
      const b64 = btoa(String.fromCharCode(...new TextEncoder().encode(csv)));
      const r = await api("/api/import/commit", { method: "POST", body: { filename: "<b data-xss=9>piege</b>.csv", content: b64,
        new_account: { name: "<b data-xss=3>Compte</b>", institution: "<i data-xss=10>Banque</i>", type: "courant" } } });
      await api("/api/settings", { method: "PUT", body: { prenom: "<img data-xss=4 src=x>" } });
      await api("/api/rules", { method: "POST", body: { pattern: "<i data-xss=5>", category: "loisirs" } });
      await api("/api/goals", { method: "POST", body: { name: "<u data-xss=6>Voyage</u>", target: 1000 } });
      const pea = await api("/api/accounts", { method: "POST", body: { name: "PEA <s data-xss=11>", type: "investissement" } });
      await api("/api/holdings", { method: "POST", body: { account_id: pea.id, name: "<s data-xss=7>ETF</s>", value: 100 } });
      const tx = await api("/api/transactions?q=img");
      if (tx.items[0]) await api(`/api/transactions/${tx.items[0].id}`, { method: "PATCH", body: { note: "<em data-xss=8>note</em>" } });
      state.month = null;
      await refresh();
    });
    let injected = 0, shownAsText = false;
    for (const pg of ["apercu", "depenses", "investissements", "objectifs", "comptes", "reglages"]) {
      await page.evaluate((h) => { location.hash = h; }, `#/${pg}`);
      await page.waitForTimeout(700);
      injected += await page.evaluate(() => document.querySelectorAll("[data-xss]").length);
      shownAsText = shownAsText || await page.evaluate(() => document.body.innerText.includes("data-xss=1"));
    }
    await page.evaluate(() => { location.hash = "#/depenses"; });
    await page.waitForTimeout(700);
    await page.evaluate(() => { const b = [...document.querySelectorAll('[data-action="edit-tx"]')][0]; b && b.click(); });
    await page.waitForTimeout(500);
    injected += await page.evaluate(() => document.querySelectorAll("[data-xss]").length);
    await page.evaluate(() => document.querySelectorAll("dialog").forEach((d) => d.close()));
    check("XSS stocké (libellés, comptes, objectifs, règles, notes) : aucun élément injecté", injected === 0 && pageAlerts.length === 0,
      `éléments injectés : ${injected}, alertes : ${pageAlerts.length}`);
    check("XSS : le texte piégé s'affiche comme du texte", shownAsText);

    // ------------------------------------------------------------------ 8d. 5e erreur : PIN bloqué, tous les onglets verrouillés
    const tabB = await page.context().newPage();
    tabB.on("pageerror", (e) => consoleErrors.push(String(e)));
    await tabB.goto(BASE);
    await waitLocked(tabB);
    for (const d of PIN3) await tabB.click(`#verrou .pad-key[data-key="${d}"]`);
    await waitUnlocked(tabB);
    const atk = await newPage(browser, { scale: 1 });                  // quelqu'un d'autre, sans session
    await atk.page.goto(BASE);
    await waitLocked(atk.page);
    for (let i = 0; i < 3; i++) { await typePin(atk.page, WRONG); await atk.page.waitForTimeout(250); }
    await atk.page.waitForFunction(() => document.querySelector("#verrou .pad-wait").textContent.includes("Prochain essai"));
    await atk.page.waitForFunction(() => !document.querySelector('#verrou .pad-key[data-key="1"]').disabled, null, { timeout: 40000 });
    await typePin(atk.page, WRONG);
    await atk.page.waitForFunction(() => document.querySelector("#verrou .pad-wait").textContent.includes("Prochain essai"));
    const wait4 = (await atk.page.textContent("#verrou .pad-msg")).trim();
    check("4e erreur : attente de 2 min", /2 min/.test(wait4), wait4);
    await atk.page.waitForFunction(() => !document.querySelector('#verrou .pad-key[data-key="1"]').disabled, null, { timeout: 130000 });
    await typePin(atk.page, WRONG);
    await atk.page.waitForFunction(() => (document.querySelector("#verrou h1")?.textContent || "").includes("bloqué"), null, { timeout: 10000 });
    check("5e erreur : code PIN bloqué, code de secours ou biométrie proposés", (await atk.page.textContent("#verrou")).includes("onglets ouverts ont été verrouillés"));
    await atk.page.screenshot({ path: `${SHOTS}/9b-pin-bloque-5e-erreur.png` });
    const pinAfter = await atk.page.evaluate(async (p) => (await fetch("/api/verrou/pin", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pin: p }) })).status, PIN3);
    check("5e erreur : même le bon code PIN est refusé", pinAfter === 423, String(pinAfter));
    await atk.ctx.close();
    for (const [name, tab] of [["onglet 1", page], ["onglet 2", tabB]]) {
      await tab.bringToFront();
      await tab.waitForFunction(() => !document.getElementById("verrou").hidden, null, { timeout: 25000 }).catch(() => {});
      check(`5e erreur : ${name} déjà ouvert verrouillé`, await tab.evaluate(() => !document.getElementById("verrou").hidden));
    }
    await tabB.close();
    await page.bringToFront();
    await page.waitForSelector('#verrou [data-v="bio"]', { timeout: 10000 }).catch(() => {});
    await page.click('#verrou [data-v="bio"]');
    await waitUnlocked(page);
    const st = await page.evaluate(async () => api("/api/verrou"));
    check("PIN bloqué : la biométrie rouvre et remet le compteur à zéro", st.pin.failures === 0 && !st.pin.disabled, JSON.stringify(st.pin));

    // ------------------------------------------------------------------ 9. adresse 127.0.0.1 : biométrie impossible, PIN proposé
    const other = await newPage(browser, { scale: 1 });
    await other.page.goto(`http://127.0.0.1:${PORT}/`);
    await waitLocked(other.page);
    check("127.0.0.1 : pas de bouton biométrie, PIN seul", (await other.page.$$('#verrou [data-key="bio"]')).length === 0);
    await other.ctx.close();

    // ------------------------------------------------------------------ 10. inactivité (horloge simulée)
    const idle = await newPage(browser, { clock: true, scale: 1 });
    await idle.page.goto(BASE);
    await waitLocked(idle.page);
    await typePin(idle.page, PIN3);
    await waitUnlocked(idle.page);
    await idle.page.evaluate(async () => Verrou.setStatus(await api("/api/verrou/reglages", { method: "PUT", body: { idle_minutes: 1 } })));
    await idle.page.clock.fastForward("00:50");
    check("inactivité : toujours ouvert après 50 s", await idle.page.evaluate(() => document.getElementById("verrou").hidden));
    await idle.page.clock.fastForward("00:20");
    await waitLocked(idle.page);
    check("inactivité : verrouillé après 1 min", (await idle.page.textContent("#verrou .verrou-sub")).includes("1 minute sans activité"));
    await idle.ctx.close();

    // ------------------------------------------------------------------ 10b. redémarrage : la biométrie PRF ouvre les données chiffrées
    stopServer();
    startServer();
    await page.goto(BASE);
    await waitLocked(page);
    const afterRestart = await page.evaluate(() => ({
      bio: !!document.querySelector('#verrou [data-key="bio"], #verrou [data-v="bio"]'),
      text: document.getElementById("verrou").textContent }));
    check("redémarrage : biométrie proposée (appareil PRF)", afterRestart.bio && !afterRestart.text.includes("vient de démarrer"), afterRestart.text.slice(0, 120));
    await page.screenshot({ path: `${SHOTS}/10b-redemarrage-biometrie.png` });
    await page.click('#verrou .pad-key[data-key="bio"]');
    await waitUnlocked(page);
    await page.waitForSelector(".hero-value", { timeout: 10000 }).catch(() => {});
    check("redémarrage : la biométrie seule ouvre les données chiffrées", await page.isVisible(".hero-value"));
    await page.evaluate(() => { location.hash = "#/reglages"; });
    await page.waitForSelector("#securite .list-row");
    check("réglages : appareil marqué « ouvre aussi tes données après un redémarrage »", (await page.textContent("#securite .list")).includes("ouvre aussi tes données"));
    await page.locator("#securite").screenshot({ path: `${SHOTS}/10c-reglages-prf.png` });

    // ------------------------------------------------------------------ 10c. appareil sans PRF : après un redémarrage, le PIN d'abord
    const noPrf = await newPage(browser, { authenticator: true, prf: false, scale: 1 });
    await noPrf.page.goto(BASE);
    await waitLocked(noPrf.page);
    await typePin(noPrf.page, PIN3);
    await waitUnlocked(noPrf.page);
    await noPrf.page.evaluate(async () => { await Verrou.call("/api/verrou/confirmer", { method: "POST", body: { pin: "739264" } }); await Verrou.enroll(); });
    const both = await noPrf.page.evaluate(async () => api("/api/verrou/biometrie"));
    check("second appareil sans PRF : inscrit, n'ouvre pas les données après un redémarrage", both.length === 2 && both.filter((k) => k.opens_data).length === 1, JSON.stringify(both.map((k) => k.opens_data)));
    stopServer();
    startServer();
    await noPrf.page.goto(BASE);
    await waitLocked(noPrf.page);
    const opts = await noPrf.page.evaluate(async () => (await fetch("/api/verrou/biometrie/options", { method: "POST" })).json());
    check("redémarrage : seuls les appareils PRF sont proposés au serveur", (opts.allowCredentials || []).length === 1, String((opts.allowCredentials || []).length));
    await noPrf.page.click('#verrou .pad-key[data-key="bio"]').catch(() => {});
    await noPrf.page.waitForFunction(() => /annulée|non reconnue|PIN/.test(document.querySelector("#verrou .pad-msg")?.textContent || ""), null, { timeout: 20000 }).catch(() => {});
    check("appareil sans PRF après redémarrage : refus propre, PIN proposé", await noPrf.page.evaluate(() => !document.getElementById("verrou").hidden), (await msg(noPrf.page)).trim());
    await typePin(noPrf.page, PIN3);
    await waitUnlocked(noPrf.page);
    check("appareil sans PRF : le PIN ouvre les données", true);
    await noPrf.ctx.close();
    await page.goto(BASE);
    await waitLocked(page);

    // ------------------------------------------------------------------ 10d. biométrie refusée (en dernier : le capteur virtuel reste ensuite en échec)
    await cdp.send("WebAuthn.setUserVerified", { authenticatorId, isUserVerified: false });
    await page.click('#verrou .pad-key[data-key="bio"]');
    await page.waitForFunction(() => /annulée|refusée/.test(document.querySelector("#verrou .pad-msg").textContent), null, { timeout: 20000 });
    check("biométrie refusée : message et retour au PIN", true, (await msg(page)).trim());
    await page.screenshot({ path: `${SHOTS}/6-biometrie-refusee.png` });
    await typePin(page, PIN3);
    await waitUnlocked(page);
    check("biométrie refusée : le PIN déverrouille", true);
    await page.click(".nav-lock");
    await waitLocked(page);

    // ------------------------------------------------------------------ 11. appareil sans biométrie (réinitialisation par la ligne de commande)
    const refused = cliReset();
    check("réinitialisation en ligne de commande refusée tant que l'application est ouverte", !refused.ok && refused.out.includes("arrête d'abord"),
      refused.out.trim().slice(0, 120));
    stopServer();
    const done = cliReset();
    check("réinitialisation en ligne de commande, application arrêtée : acceptée", done.ok, done.out.trim().slice(0, 120));
    startServer();
    const plain = await newPage(browser);
    await plain.page.goto(BASE);
    await plain.page.waitForFunction(() => (document.querySelector("#verrou h1")?.textContent || "").includes("Protège"), null, { timeout: 10000 });
    check("après réinitialisation : nouveau PIN demandé", true);
    await typePin(plain.page, PIN);
    await plain.page.waitForFunction(() => document.querySelector("#verrou h1").textContent.includes("Confirme"));
    await typePin(plain.page, PIN);
    await plain.page.check('[data-v="noted"]');
    await plain.page.click('[data-v="next"]');
    await plain.page.waitForSelector('[data-v="skip"]');
    check("sans capteur : message et choix « Continuer avec le code PIN »", (await plain.page.textContent("#verrou .verrou-sub")).includes("Aucun capteur"));
    await plain.page.screenshot({ path: `${SHOTS}/10-sans-biometrie.png` });
    await plain.page.click('[data-v="skip"]');
    await waitUnlocked(plain.page);
    await plain.page.waitForFunction(() => document.querySelector("#main .card.empty, #main .hero-value"), null, { timeout: 10000 });
    check("réinitialisation sans code : données chiffrées effacées (accueil vide)",
      await plain.page.evaluate(() => !document.querySelector(".hero-value") && document.body.innerText.includes("Ton tableau de bord financier")));
    // mobile
    await plain.page.setViewportSize({ width: 390, height: 844 });
    await plain.page.click(".nav-lock");
    await waitLocked(plain.page);
    await plain.page.screenshot({ path: `${SHOTS}/11-mobile.png` });
    const overflow = await plain.page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
    check("écran de verrouillage sur téléphone : pas de débordement", !overflow);
    await plain.ctx.close();
  } catch (err) {
    check("exception pendant le parcours", false, String(err).split("\n")[0]);
  } finally {
    await browser.close();
  }
  const csp = consoleErrors.filter((e) => /Content Security Policy|Refused to/i.test(e));
  check("aucune violation de la CSP dans la console", csp.length === 0, csp.join(" | ").slice(0, 300));
  const others = consoleErrors.filter((e) => !/401|Failed to load resource/.test(e) && !/Content Security Policy/.test(e));
  check("aucune erreur JavaScript", others.length === 0, others.join(" | ").slice(0, 400));
  console.log(results.join("\n"));
  console.log(`\n${results.filter((r) => r.startsWith("OK")).length}/${results.length} vérifications réussies`);
})();
