/* Patrimoine — verrouillage : code PIN à 6 chiffres, code de secours et biométrie (WebAuthn).
   Le jeton de session reste en mémoire de cet onglet (ni cookie, ni stockage du navigateur) : recharger la page,
   fermer ou quitter l'onglet, ou rester inactif verrouille. Le serveur refuse toute donnée sans jeton valable.
   Les règles des codes trop simples sont les mêmes que dans verrou.py (le serveur a le dernier mot). */
"use strict";

const Verrou = (() => {
  const IDLE_CHECK_MS = 5000;
  const BEAT_MS = 60000;
  let token = null;                 // jeton de session : en mémoire seulement
  let status = null;                // dernier état public renvoyé par /api/verrou
  let unlocked = false;
  let hooks = { onUnlock: async () => {}, onLock: () => {}, onResume: async () => {} };
  let resume = null;                // étape à reprendre après déverrouillage (données simples, ex. coller l'adresse de la banque)
  let unlockInfo = {};              // ce que le serveur signale à l'ouverture (essais ratés, appareils retirés)
  let lastActivity = Date.now();
  let lastBeat = 0;
  let hiddenAt = null;
  let bgTimer = null;
  let ceremony = false;             // fenêtre biométrique du système ouverte : ne pas verrouiller pendant ce temps
  let activePad = null;
  let countdown = null;
  let autoBioTried = false;
  let httpsTried = false;           // passage en https essayé une fois par chargement de page
  const root = () => document.getElementById("verrou");
  const escv = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const plural = (n, word) => `${n} ${word}${n > 1 ? "s" : ""}`;

  // ---------------------------------------------------------------- icônes
  const SVG = {
    finger: '<path d="M7.5 4.8A8 8 0 0 1 20 11.5"/><path d="M4 11.5a8 8 0 0 1 1.3-4.4"/><path d="M12 11.5v1.5a10 10 0 0 1-2 6"/><path d="M8 11.5a4 4 0 0 1 8 0v1a14 14 0 0 1-1 5.3"/><path d="M4.8 15.8A12 12 0 0 0 5 14v-2.5"/><path d="M17.8 19a18 18 0 0 0 .6-2.5"/><path d="M7.6 20.2a14 14 0 0 0 1-2"/>',
    back: '<path d="M21 6H9l-6 6 6 6h12a1 1 0 0 0 1-1V7a1 1 0 0 0-1-1z"/><path d="M17 10l-4 4M13 10l4 4"/>',
    key: '<circle cx="8" cy="15" r="4"/><path d="M10.8 12.2L20 3M16 7l3 3M14 9l2 2"/>',
  };
  // logo : cairn de trois galets, en couleurs (pas un pictogramme au trait)
  const MARK = '<svg width="38" height="38" viewBox="0 0 64 64" aria-hidden="true"><g transform="translate(0 -4)"><path d="M12 50C12 43.5 21 41 32 41C44 41 53 43.5 53 49.5C53 55 44 57 31 57C19 57 12 55.5 12 50Z" fill="#5B3FD0"></path><path transform="translate(0 -0.8)" d="M14.5 35.5C14 30.5 21 28.5 29.5 28.5C38 28.5 44 30.5 44 34.5C44 39 37.5 40.5 29 40.5C20.5 40.5 15 39.5 14.5 35.5Z" fill="#8B6CF2"></path><path transform="translate(0 -2)" d="M25 23C25 19 29.5 17 35 17C40.5 17 45 18.8 45 22.5C45 26.5 40.5 28 35 28C29 28 25 26.5 25 23Z" fill="#C4B5FD"></path></g></svg>';
  const svg = (name, size = 22) => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${SVG[name]}</svg>`;

  const NOTE = "patrimoine-verrou";
  function remember(note) { try { sessionStorage.setItem(NOTE, JSON.stringify(note)); } catch { /* stockage indisponible */ } }
  function recall() {
    try { const v = JSON.parse(sessionStorage.getItem(NOTE) || "null"); sessionStorage.removeItem(NOTE); return v || {}; }
    catch { return {}; }
  }

  // ---------------------------------------------------------------- appels au serveur
  async function call(path, { method = "GET", body } = {}) {
    const headers = {};
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (token) headers.Authorization = `Bearer ${token}`;
    const res = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), cache: "no-store" });
    let data = null;
    try { data = await res.json(); } catch { /* réponse vide */ }
    if (!res.ok) {
      const err = new Error((data && typeof data.detail === "string" && data.detail) || `Erreur ${res.status}`);
      err.status = res.status;
      err.data = data || {};
      throw err;
    }
    return data;
  }

  // ---------------------------------------------------------------- codes trop simples (mêmes règles que verrou.py)
  const COMMON = new Set(("147258 258369 369258 963852 852741 741852 147852 258147 852963 369147 159753 357159 951357 753951 "
    + "159357 357951 147369 963741 741963 789456 456123 123789 789123 321654 654987 987321 102030 010203 112358 314159 "
    + "271828 142857 100200 200300 520131 520521 201314 131420 123654 654123 123987 121314 212223 135790 246810 142536 "
    + "123465 123457 123458 123459 123450 012346 741258 852369 258456 456852 753159 202122 123124 123412 123451 124578 "
    + "125478 134679 147896 963214 321456 987456 741236 236987 159632 357896 951236 102938 019283 564738 918273 123698 "
    + "987123 369852 123455 128500 132435 141627 162534 192837 235689 315475 362436 415263 420247 784512 787898 794613 "
    + "906090").split(" "));
  // lignes droites de 3 touches du pavé (0 sous le 8), dans les deux sens ; petites suites de pas 1 ou 2
  const PAD_LINES = new Set(["123", "456", "789", "147", "258", "369", "580", "159", "357"].flatMap((l) => [l, [...l].reverse().join("")]));
  const easyHalf = (h) => { const d = [...h].map(Number); return PAD_LINES.has(h) || (d[1] - d[0] === d[2] - d[1] && [1, 2].includes(Math.abs(d[1] - d[0]))); };
  const validDay = (d, m) => m >= 1 && m <= 12 && d >= 1 && d <= (m === 2 ? 29 : [4, 6, 9, 11].includes(m) ? 30 : 31);
  function looksLikeDate(pin) {
    const a = +pin.slice(0, 2), b = +pin.slice(2, 4), c = +pin.slice(4);
    if (validDay(a, b) || validDay(b, a) || validDay(c, b)) return true;
    const yearFirst = +pin.slice(0, 4), yearLast = +pin.slice(2);
    return (yearFirst >= 1930 && yearFirst <= 2039 && c >= 1 && c <= 12) || (a >= 1 && a <= 12 && yearLast >= 1930 && yearLast <= 2039);
  }
  function pinProblem(pin) {
    if (!/^\d{6}$/.test(pin || "")) return "Le code PIN fait exactement 6 chiffres.";
    if (new Set(pin).size <= 2) return "Trop peu de chiffres différents (comme 111111 ou 121212) : choisis un code moins prévisible.";
    const d = [...pin].map(Number);
    const steps = new Set(d.slice(1).map((x, i) => (x - d[i] + 10) % 10));
    if (steps.size === 1 && [1, 2, 8, 9].includes([...steps][0])) return "C'est une suite de chiffres (comme 123456 ou 654321) : trop facile à deviner.";
    if (pin === [...pin].reverse().join("")) return "C'est un code miroir (comme 123321) : trop facile à deviner.";
    if (pin.slice(0, 3) === pin.slice(3) || (pin[0] === pin[1] && pin[2] === pin[3] && pin[4] === pin[5])) return "Le code se répète (comme 123123 ou 112233) : trop facile à deviner.";
    if (COMMON.has(pin)) return "Ce code fait partie des plus utilisés : choisis-en un autre.";
    if (easyHalf(pin.slice(0, 3)) && easyHalf(pin.slice(3))) return "C'est un motif (deux lignes du pavé ou deux petites suites, comme 852456 ou 135246) : trop facile.";
    if (looksLikeDate(pin)) return "Ce code ressemble à une date (anniversaire, année…) : choisis-en un autre.";
    return null;
  }

  // ---------------------------------------------------------------- pavé numérique
  function pad(container, { onComplete, bio = null }) {
    container.classList.add("pad");
    container.innerHTML = `
      <div class="pad-dots" role="img" aria-label="Aucun chiffre saisi sur 6">${"<span></span>".repeat(6)}</div>
      <div class="pad-msg" aria-live="assertive"></div>
      <div class="pad-wait" aria-live="polite"></div>
      <div class="pad-keys">
        ${[1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => `<button type="button" class="pad-key" data-key="${n}">${n}</button>`).join("")}
        ${bio ? `<button type="button" class="pad-key alt" data-key="bio" aria-label="Déverrouiller avec la biométrie" title="Biométrie">${svg("finger", 28)}</button>` : '<span class="pad-spacer" aria-hidden="true"></span>'}
        <button type="button" class="pad-key" data-key="0">0</button>
        <button type="button" class="pad-key alt" data-key="del" aria-label="Effacer le dernier chiffre" title="Effacer">${svg("back", 26)}</button>
      </div>`;
    let entry = "";
    let busy = false;
    const dots = container.querySelector(".pad-dots");
    const msg = container.querySelector(".pad-msg");
    const wait = container.querySelector(".pad-wait");
    const draw = () => {
      [...dots.children].forEach((dot, i) => dot.classList.toggle("on", i < entry.length));
      dots.setAttribute("aria-label", entry.length ? `${plural(entry.length, "chiffre")} saisi${entry.length > 1 ? "s" : ""} sur 6` : "Aucun chiffre saisi sur 6");
    };
    const p = {
      el: container,
      locked: false,
      message(text, bad = false) { msg.textContent = text || ""; msg.classList.toggle("bad", !!bad); },
      wait(text) { wait.textContent = text || ""; },
      clear() { entry = ""; draw(); },
      fail(text) {                       // erreur : on efface la saisie et on secoue les points
        entry = "";
        draw();
        p.message(text, true);
        dots.classList.remove("shake");
        void dots.offsetWidth;
        dots.classList.add("shake");
      },
      disable(on) { container.querySelectorAll(".pad-key").forEach((b) => { if (b.dataset.key !== "bio") b.disabled = on; }); },
      press(key) {
        if (busy) return;
        if (key === "bio") { if (bio) bio(); return; }
        if (p.locked) return;
        if (key === "del") { entry = entry.slice(0, -1); draw(); return; }
        if (key === "clear") { entry = ""; draw(); return; }
        if (!/^\d$/.test(key) || entry.length >= 6) return;
        entry += key;
        draw();
        if (entry.length === 6) submit();
      },
    };
    async function submit() {
      const pin = entry;
      busy = true;
      p.disable(true);
      try {
        const out = await onComplete(pin);
        if (out && out.error) p.fail(out.error);
      } catch (err) {
        p.fail(err.message || String(err));
      } finally {
        busy = false;
        if (container.isConnected && !p.locked) p.disable(false);
      }
    }
    container.querySelector(".pad-keys").addEventListener("click", (e) => {
      const b = e.target.closest("[data-key]");
      if (b && !b.disabled) p.press(b.dataset.key);
    });
    draw();
    activePad = p;
    return p;
  }
  document.addEventListener("keydown", (e) => {
    if (!activePad || !activePad.el.isConnected || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.target.closest && e.target.closest("input, textarea, select")) return;
    if (/^\d$/.test(e.key)) { activePad.press(e.key); e.preventDefault(); }
    else if (e.key === "Backspace") { activePad.press("del"); e.preventDefault(); }
    else if (e.key === "Escape" && root().contains(activePad.el)) activePad.press("clear");
  });

  // ---------------------------------------------------------------- écran plein
  function screen({ title, text = "", body = "", links = "" }) {
    clearInterval(countdown);
    countdown = null;
    activePad = null;
    const r = root();
    r.innerHTML = `<div class="verrou-box" role="dialog" aria-modal="true" aria-labelledby="verrou-titre">
      <div class="verrou-mark" aria-hidden="true">${MARK}</div>
      <h1 id="verrou-titre">${escv(title)}</h1>
      ${text ? `<p class="verrou-sub">${text}</p>` : ""}
      <div class="verrou-body">${body}</div>
      ${links ? `<div class="verrou-links">${links}</div>` : ""}
    </div>`;
    return r;
  }
  function cover() {
    document.body.classList.add("verrouille");
    root().hidden = false;
    for (const sel of [".app", "#modal-root"]) { const el = document.querySelector(sel); if (el) el.inert = true; }
  }
  function uncover() {
    clearInterval(countdown);
    document.body.classList.remove("verrouille");
    root().hidden = true;
    root().innerHTML = "";
    activePad = null;
    for (const sel of [".app", "#modal-root"]) { const el = document.querySelector(sel); if (el) el.inert = false; }
  }
  const lineBox = (r) => {          // petite zone de message hors pavé (écrans à boutons)
    const m = r.querySelector('[data-v="msg"]');
    return { message(text, bad = false) { if (m) { m.textContent = text || ""; m.classList.toggle("bad", !!bad); } } };
  };
  function startCountdown(p, seconds) {
    clearInterval(countdown);
    const until = Date.now() + seconds * 1000;
    p.locked = true;
    p.disable(true);
    const tick = () => {
      if (!p.el.isConnected) { clearInterval(countdown); return; }
      const left = Math.max(0, Math.ceil((until - Date.now()) / 1000));
      if (left <= 0) {
        clearInterval(countdown);
        countdown = null;
        p.locked = false;
        p.disable(false);
        p.wait("");
        p.message("Tu peux réessayer.");
        return;
      }
      p.wait(`Prochain essai dans ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`);
    };
    tick();
    countdown = setInterval(tick, 1000);
  }

  // ---------------------------------------------------------------- biométrie (WebAuthn)
  const b64u = {
    enc(buf) {
      let s = "";
      for (const byte of new Uint8Array(buf)) s += String.fromCharCode(byte);
      return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    },
    dec(str) {
      const s = atob(str.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (str.length % 4)) % 4));
      return Uint8Array.from(s, (c) => c.charCodeAt(0)).buffer;
    },
  };
  // extension « PRF » : l'appareil calcule, après l'empreinte ou le visage, un secret propre à la clé d'accès ; le
  // serveur s'en sert pour ouvrir les données chiffrées (biométrie suffisante dès le redémarrage). Sans cette
  // extension (appareil ou navigateur qui ne la connaît pas), rien ne change : le PIN ouvre les données au démarrage.
  const prfIn = (v) => (v && typeof v.first === "string" ? { first: b64u.dec(v.first) } : v);
  const withPrf = (ext) => {
    if (!ext || !ext.prf) return ext;
    const prf = {};
    if (ext.prf.eval) prf.eval = prfIn(ext.prf.eval);
    if (ext.prf.evalByCredential) prf.evalByCredential = Object.fromEntries(Object.entries(ext.prf.evalByCredential).map(([id, v]) => [id, prfIn(v)]));
    return { ...ext, prf };
  };
  const toCreate = (o) => ({ ...o, challenge: b64u.dec(o.challenge), user: { ...o.user, id: b64u.dec(o.user.id) },
    excludeCredentials: (o.excludeCredentials || []).map((c) => ({ ...c, id: b64u.dec(c.id) })), extensions: withPrf(o.extensions) });
  const toGet = (o) => ({ ...o, challenge: b64u.dec(o.challenge), allowCredentials: (o.allowCredentials || []).map((c) => ({ ...c, id: b64u.dec(c.id) })),
    extensions: withPrf(o.extensions) });
  function prfOutput(c) {
    try {
      const first = c.getClientExtensionResults().prf?.results?.first;
      return first && first.byteLength === 32 ? b64u.enc(first) : null;
    } catch { return null; }
  }
  function credentialJSON(c) {
    const r = c.response;
    // le secret PRF part dans son propre champ (prf), jamais dans le reste de la réponse
    const { prf, ...extensions } = c.getClientExtensionResults ? c.getClientExtensionResults() : {};
    const out = { id: c.id, rawId: b64u.enc(c.rawId), type: c.type, authenticatorAttachment: c.authenticatorAttachment || null,
      clientExtensionResults: extensions, response: { clientDataJSON: b64u.enc(r.clientDataJSON) } };
    if (r.attestationObject) {
      out.response.attestationObject = b64u.enc(r.attestationObject);
      out.response.transports = r.getTransports ? r.getTransports() : [];
    }
    if (r.authenticatorData) {
      out.response.authenticatorData = b64u.enc(r.authenticatorData);
      out.response.signature = b64u.enc(r.signature);
      if (r.userHandle) out.response.userHandle = b64u.enc(r.userHandle);
    }
    return out;
  }
  async function bioSupport() {
    const webauthn = !!(window.PublicKeyCredential && navigator.credentials && navigator.credentials.get);
    const hostOk = location.hostname === "localhost";
    let platform = false;
    if (webauthn && PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable) {
      try { platform = await PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable(); } catch { platform = false; }
    }
    return { webauthn, hostOk, platform };
  }
  function bioError(err) {
    if (err && err.status) return err.message;                       // refus du serveur, déjà expliqué
    switch (err && err.name) {
      case "NotAllowedError": return "Biométrie annulée ou non reconnue. Tape ton code PIN.";
      case "SecurityError": return "La biométrie demande l'adresse localhost:8502, sans avertissement de sécurité. Tape ton code PIN.";
      case "InvalidStateError": return "Cet appareil est déjà enregistré pour Patrimoine.";
      case "NotSupportedError": return "Cet appareil ne propose pas de biométrie compatible. Utilise ton code PIN.";
      default: return `${(err && err.message) || err} Utilise ton code PIN.`;
    }
  }
  async function tryBio(box) {
    if (ceremony) return;
    ceremony = true;
    box.message("Confirme avec ton empreinte, ton visage ou ton téléphone…");
    try {
      const opts = await call("/api/verrou/biometrie/options", { method: "POST" });
      const cred = await navigator.credentials.get({ publicKey: toGet(opts) });
      const res = await call("/api/verrou/biometrie/verifier", { method: "POST", body: { credential: credentialJSON(cred), prf: prfOutput(cred) } });
      ceremony = false;
      await opened(res);
    } catch (err) {
      box.message(bioError(err), true);
    } finally {
      ceremony = false;
    }
  }
  async function confirmBio() {
    const support = await bioSupport();
    if (!support.webauthn || !support.hostOk) throw new Error("Biométrie indisponible ici : tape ton code PIN.");
    ceremony = true;
    try {
      const opts = await call("/api/verrou/biometrie/options", { method: "POST" });
      const cred = await navigator.credentials.get({ publicKey: toGet(opts) });
      await call("/api/verrou/confirmer", { method: "POST", body: { credential: credentialJSON(cred), prf: prfOutput(cred) } });
    } catch (err) {
      throw new Error(bioError(err));
    } finally {
      ceremony = false;
    }
  }
  async function enroll() {
    const support = await bioSupport();
    if (!support.webauthn) throw new Error("Ce navigateur ne propose pas la biométrie (WebAuthn).");
    if (!support.hostOk) throw new Error("La biométrie fonctionne seulement à l'adresse localhost:8502 : ouvre Patrimoine par son icône.");
    ceremony = true;
    try {
      const opts = await call("/api/verrou/biometrie/inscription/options", { method: "POST" });
      const cred = await navigator.credentials.create({ publicKey: toCreate(opts) });
      return await call("/api/verrou/biometrie/inscription", { method: "POST", body: { credential: credentialJSON(cred), attachment: cred.authenticatorAttachment || "", prf: prfOutput(cred) } });
    } catch (err) {
      if (err.status) throw err;
      throw new Error(bioError(err).replace(/ (Tape|Utilise) ton code PIN\.$/, ""));
    } finally {
      ceremony = false;
    }
  }

  // ---------------------------------------------------------------- écrans
  function recoveryHTML(code) {
    return `<div class="secours-code" aria-label="Code de secours">${escv(code)}</div>
      <ul class="verrou-list">
        <li>Il remplace le code PIN si tu l'oublies, ou s'il est bloqué après trop d'essais.</li>
        <li>Tes données sont chiffrées avec ces deux codes : sans le code PIN <b>ni</b> ce code, elles sont perdues (sauf sauvegarde exportée).</li>
        <li>Note-le sur papier ou dans un gestionnaire de mots de passe, <b>pas</b> dans un fichier de cet ordinateur.</li>
        <li>Il ne sera plus affiché.</li>
      </ul>
      <label class="verrou-check"><input type="checkbox" data-v="noted"> Je l'ai noté en lieu sûr</label>`;
  }
  function showRecovery(code, next, title = "Ton code de secours", text = "Garde ce code : c'est ta seule solution si le code PIN est perdu ou bloqué.") {
    const r = screen({ title, text,
      body: `${recoveryHTML(code)}<button type="button" class="btn primary" data-v="next" disabled>Continuer</button>` });
    const box = r.querySelector('[data-v="noted"]'), btn = r.querySelector('[data-v="next"]');
    box.addEventListener("change", () => { btn.disabled = !box.checked; });
    btn.addEventListener("click", () => next());
  }
  function setupPin(message = "") {
    const r = screen({ title: "Protège Patrimoine", text: "Choisis un code PIN à 6 chiffres. Il chiffre aussi tes données sur cet ordinateur, et sera demandé à chaque ouverture, après quelques minutes sans activité et quand tu quittes l'onglet.",
      body: '<div id="pad"></div>' });
    const p = pad(r.querySelector("#pad"), {
      onComplete: async (pin) => {
        const why = pinProblem(pin);
        if (why) return { error: why };
        confirmSetup(pin);
        return null;
      },
    });
    if (message) p.message(message, true);
  }
  function confirmSetup(first) {
    const r = screen({ title: "Confirme ton code", text: "Tape le même code une seconde fois.", body: '<div id="pad"></div>',
      links: '<button type="button" class="link-btn" data-v="back">Recommencer</button>' });
    r.querySelector('[data-v="back"]').addEventListener("click", () => setupPin());
    pad(r.querySelector("#pad"), {
      onComplete: async (pin) => {
        if (pin !== first) { setupPin("Les deux codes ne correspondent pas. Recommence."); return null; }
        let res;
        try { res = await call("/api/verrou/creer", { method: "POST", body: { pin: first, confirmation: pin } }); }
        catch (err) {
          if (err.status === 409) { showLock(); return null; }      // un code existe déjà (autre onglet)
          setupPin(err.message);
          return null;
        }
        token = res.token;
        status = res.status;
        showRecovery(res.recovery_code, () => offerBio());
        return null;
      },
    });
  }
  async function offerBio() {
    const s = await bioSupport();
    if (!s.webauthn || !s.hostOk) {
      const r = screen({ title: "Code PIN enregistré",
        text: s.hostOk ? "Ce navigateur ne propose pas la biométrie : le code PIN suffira."
          : "La biométrie fonctionne seulement à l'adresse localhost:8502 (pas 127.0.0.1). Tu pourras l'activer plus tard dans Réglages.",
        body: '<button type="button" class="btn primary" data-v="go">Ouvrir Patrimoine</button>' });
      r.querySelector('[data-v="go"]').addEventListener("click", () => finish());
      return;
    }
    const r = screen({ title: "Déverrouiller aussi avec la biométrie ?",
      text: s.platform ? "Empreinte ou visage reconnus par cet appareil (capteur du Chromebook, Windows Hello, Touch ID…), ou ton téléphone. La donnée biométrique ne quitte jamais l'appareil : Patrimoine reçoit seulement une signature."
        : "Aucun capteur biométrique n'a été détecté sur cet appareil. Tu peux utiliser ton téléphone (Face ID, empreinte) ou une clé de sécurité, ou garder seulement le code PIN.",
      body: `<div class="verrou-actions"><button type="button" class="btn primary" data-v="enroll">${svg("finger", 18)} ${s.platform ? "Activer la biométrie" : "Utiliser mon téléphone"}</button>
        <button type="button" class="btn" data-v="skip">${s.platform ? "Plus tard" : "Continuer avec le code PIN"}</button></div>
        <div class="pad-msg" data-v="msg" aria-live="assertive"></div>` });
    r.querySelector('[data-v="skip"]').addEventListener("click", () => finish());
    const btn = r.querySelector('[data-v="enroll"]');
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        await enroll();
        status = await call("/api/verrou/reglages", { method: "PUT", body: { preferred: "biometrie" } });
        await finish();
      } catch (err) {
        if (err.status === 401) { showLock("Session expirée : tape ton nouveau code PIN."); return; }
        lineBox(r).message(err.message, true);
        btn.disabled = false;
      }
    });
  }
  // ---------------------------------------------------------------- cadenas : passage en https
  // La page ouverte en http (lanceur, favori, retour de la banque) passe en https seulement si le navigateur reconnaît
  // le certificat de Patrimoine : sinon elle reste en http, sans avertissement ni blocage.
  async function httpsReady() {
    if (!["localhost", "127.0.0.1"].includes(location.hostname)) return false;
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 3000);
    try {
      const r = await fetch(`https://${location.host}/api/https/sonde`, { mode: "cors", credentials: "omit", cache: "no-store", signal: ctl.signal });
      return r.status === 204;
    } catch { return false; } finally { clearTimeout(timer); }
  }
  const httpsHere = (search = location.search) => `https://${location.host}${location.pathname}${search}${location.hash}`;
  const justSecured = () => new URLSearchParams(location.search).has("cadenas");

  async function showLock(message = "") {
    cover();
    try { status = await call("/api/verrou"); }
    catch {
      const r = screen({ title: "Patrimoine ne répond pas", text: "Le serveur de l'application n'est pas joignable. Relance Patrimoine depuis son icône, puis réessaie.",
        body: '<button type="button" class="btn primary" data-v="retry">Réessayer</button>' });
      r.querySelector('[data-v="retry"]').addEventListener("click", () => showLock(message));
      return;
    }
    if (!httpsTried && location.protocol === "http:" && status.https) {
      httpsTried = true;
      if (await httpsReady()) { location.replace(httpsHere()); return; }
    }
    if (justSecured() && location.protocol === "https:") {
      history.replaceState(null, "", `${location.pathname}${location.hash}`);
      message = "Connexion sécurisée (https) activée : déverrouille Patrimoine pour continuer.";
    }
    if (!status.configured) { setupPin(); return; }
    if (status.pin.disabled) { disabledScreen(); return; }
    const support = await bioSupport();
    // après un redémarrage, les données sont encore chiffrées : le code PIN (ou de secours) les ouvre, et la biométrie
    // seulement pour un appareil qui sait les ouvrir (extension PRF)
    const pinFirst = status.vault_open === false && !(status.passkeys_open_data > 0);
    const canBio = status.passkeys > 0 && support.webauthn && support.hostOk && !pinFirst;
    // le motif du dernier verrouillage (onglet quitté…) ne compte plus après un redémarrage : on explique plutôt l'absence de biométrie
    const restarted = pinFirst && status.passkeys > 0;
    const hint = restarted ? "Patrimoine vient de démarrer : tape ton code PIN (il ouvre tes données chiffrées). Ensuite, la biométrie suffira." : "Tape ton code PIN pour continuer.";
    const r = screen({ title: "Patrimoine est verrouillé", text: escv(restarted ? hint : message || hint), body: '<div id="pad"></div>',
      links: `<button type="button" class="link-btn" data-v="forgot">Code oublié ?</button>${canBio ? `<button type="button" class="link-btn" data-v="bio">Utiliser la biométrie</button>` : ""}` });
    const p = pad(r.querySelector("#pad"), { bio: canBio ? () => tryBio(p) : null, onComplete: (pin) => submitPin(pin, p) });
    r.querySelector('[data-v="forgot"]').addEventListener("click", () => recoveryScreen(false));
    r.querySelector('[data-v="bio"]')?.addEventListener("click", () => tryBio(p));
    if (status.pin.wait > 0) { p.message("Trop d'essais incorrects.", true); startCountdown(p, status.pin.wait); }
    else if (status.pin.failures) p.message(`${plural(status.pin.failures, "essai")} incorrect${status.pin.failures > 1 ? "s" : ""} d'affilée. Encore ${plural(status.pin.tries_before_disable, "essai")} avant le blocage du code PIN.`);
    if (canBio && status.preferred === "biometrie" && !autoBioTried && document.visibilityState === "visible" && document.hasFocus()) {
      autoBioTried = true;
      tryBio(p);
    }
  }
  async function submitPin(pin, p) {
    try {
      await opened(await call("/api/verrou/pin", { method: "POST", body: { pin } }));
      return null;
    } catch (err) {
      if (err.status === 429) { p.fail(err.message); startCountdown(p, err.data.wait || 30); return null; }
      if (err.status === 423) {
        // l'état connu date d'avant cet essai (4 erreurs) : on le relit pour afficher le bon écran
        try { status = await call("/api/verrou"); } catch { /* serveur muet : la réponse suffit */ }
        disabledScreen({ wrong: !!err.data.wrong, blocked: err.data.blocked });
        return null;
      }
      return { error: err.message };
    }
  }
  async function disabledScreen({ wrong = false, blocked: known } = {}) {
    const support = await bioSupport();
    const canBio = status && status.passkeys > 0 && support.webauthn && support.hostOk && (status.vault_open !== false || status.passkeys_open_data > 0);
    const limit = (status && status.pin.limit) || 5;
    const blocked = typeof known === "boolean" ? known : !status || status.pin.failures >= limit;
    const why = blocked ? `Après ${limit} essais incorrects, le code PIN est bloqué et les onglets ouverts ont été verrouillés : déverrouille avec ton code de secours${canBio ? " ou la biométrie" : ""}.`
      : "Ton nouveau code PIN n'a pas encore été choisi : déverrouille avec ton code de secours.";
    const r = screen({ title: blocked ? "Code PIN bloqué" : "Code de secours",
      text: `${wrong ? "Code incorrect. " : ""}${why}`,
      body: `<div class="verrou-actions"><button type="button" class="btn primary" data-v="rec">${svg("key", 18)} Utiliser le code de secours</button>${canBio ? `<button type="button" class="btn" data-v="bio">${svg("finger", 18)} Biométrie</button>` : ""}</div>
        <div class="pad-msg" data-v="msg" aria-live="assertive"></div>` });
    r.querySelector('[data-v="rec"]').addEventListener("click", () => recoveryScreen(true));
    r.querySelector('[data-v="bio"]')?.addEventListener("click", () => tryBio(lineBox(r)));
  }
  function recoveryScreen(blocked) {
    const r = screen({ title: "Code de secours", text: "Tape le code de secours noté à la création de ton code PIN (16 caractères ; tirets et majuscules facultatifs).",
      body: `<form class="verrou-form" data-v="form" autocomplete="off">
          <input class="input secours-input" name="code" autocomplete="off" autocapitalize="characters" spellcheck="false" maxlength="32" placeholder="XXXX-XXXX-XXXX-XXXX" aria-label="Code de secours" required>
          <button class="btn primary" type="submit">Valider</button></form>
        <div class="pad-msg" data-v="msg" aria-live="assertive"></div>
        <details class="verrou-help"><summary>Code de secours perdu ?</summary>
          <p>Sans le code PIN ni le code de secours, tes données chiffrées ne peuvent plus être ouvertes. Pour repartir de zéro, ouvre le Terminal Linux, arrête Patrimoine s'il tourne, puis tape la commande ci-dessous : elle efface le code PIN, le code de secours, la biométrie <b>et les données chiffrées</b>. Tu choisiras ensuite un nouveau code ici et pourras restaurer une sauvegarde exportée (Réglages → Restaurer).</p>
          <code>~/Patrimoine/patrimoine/.venv/bin/patrimoine verrou reinitialiser</code></details>`,
      links: blocked ? "" : '<button type="button" class="link-btn" data-v="back">Revenir au code PIN</button>' });
    const form = r.querySelector('[data-v="form"]'), input = form.querySelector("input");
    input.focus();
    r.querySelector('[data-v="back"]')?.addEventListener("click", () => showLock());
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = form.querySelector("button");
      btn.disabled = true;
      try { await opened(await call("/api/verrou/secours", { method: "POST", body: { code: input.value } })); }
      catch (err) { lineBox(r).message(err.message, true); input.select(); }
      finally { if (btn.isConnected) btn.disabled = false; }
    });
  }
  function newPin(message = "") {             // après le code de secours : nouveau PIN obligatoire
    const r = screen({ title: "Choisis un nouveau code PIN", text: "Code de secours accepté. Choisis un nouveau code à 6 chiffres.", body: '<div id="pad"></div>' });
    const p = pad(r.querySelector("#pad"), {
      onComplete: async (pin) => {
        const why = pinProblem(pin);
        if (why) return { error: why };
        confirmNewPin(pin);
        return null;
      },
    });
    if (message) p.message(message, true);
  }
  function confirmNewPin(first) {
    const r = screen({ title: "Confirme le nouveau code", text: "Tape-le une seconde fois.", body: '<div id="pad"></div>' });
    pad(r.querySelector("#pad"), {
      onComplete: async (pin) => {
        if (pin !== first) { newPin("Les deux codes ne correspondent pas. Recommence."); return null; }
        try {
          const res = await call("/api/verrou/changer", { method: "POST", body: { new: first, confirmation: pin } });
          status = res.status;
          // l'ancien code de secours a été consommé : le serveur en donne un neuf
          if (res.recovery_code) showRecovery(res.recovery_code, () => finish(), "Ton nouveau code de secours");
          else await finish();
        } catch (err) {
          if (err.status === 401 && err.data.locked) { showLock("Session expirée : recommence avec ton code de secours."); return null; }
          newPin(err.message);
        }
        return null;
      },
    });
  }

  // ---------------------------------------------------------------- ouverture et verrouillage
  async function opened(res) {
    token = res.token;
    status = res.status || status;
    unlockInfo = { failedAttempts: res.failed_attempts || 0, removedDevices: res.removed_devices || 0 };
    if (res.must_change) { newPin(); return; }
    // premier déverrouillage après la mise à jour : les données viennent d'être chiffrées avec un nouveau code de secours
    if (res.recovery_code) {
      showRecovery(res.recovery_code, () => finish(), "Tes données sont maintenant chiffrées",
        "Elles ne s'ouvrent plus qu'avec ton code PIN ou ce nouveau code de secours. L'ancien code de secours ne marche plus : note celui-ci.");
      return;
    }
    await finish();
  }
  async function finish() {
    unlocked = true;
    uncover();
    lastActivity = Date.now();
    lastBeat = Date.now();
    try { await hooks.onUnlock(unlockInfo); } catch (err) { console.error(err); }
    unlockInfo = {};
    if (resume) {
      const data = resume;
      resume = null;
      try { await hooks.onResume(data); } catch (err) { console.error(err); }
    }
  }
  const REASONS = {
    inactivite: () => { const m = (status && status.idle_minutes) || 5; return `Verrouillé après ${plural(m, "minute")} sans activité.`; },
    "arriere-plan": () => "Verrouillé quand tu as quitté l'onglet.",
    expire: () => "Session expirée : tape ton code PIN pour continuer.",
    manuel: () => "",
  };
  function lock(reason = "manuel", { everywhere = reason === "manuel", reload = true } = {}) {
    if (!unlocked) return;
    unlocked = false;
    const old = token;
    token = null;
    clearTimeout(bgTimer);
    hiddenAt = null;
    if (old) {
      fetch("/api/verrou/verrouiller", { method: "POST", keepalive: true, cache: "no-store",
        headers: { Authorization: `Bearer ${old}`, "Content-Type": "application/json" }, body: JSON.stringify({ everywhere }) }).catch(() => {});
    }
    try { hooks.onLock(reason); } catch (err) { console.error(err); }
    remember({ message: (REASONS[reason] || REASONS.manuel)(), resume });
    resume = null;
    if (reload) location.reload();
  }

  // activité : clavier, souris, toucher, défilement (le serveur est prévenu au plus une fois par minute)
  function activity() {
    lastActivity = Date.now();
    if (unlocked && token && Date.now() - lastBeat > BEAT_MS) {
      lastBeat = Date.now();
      call("/api/verrou/actif", { method: "POST" })
        .then((r) => { if (status && r) status.idle_minutes = r.idle_minutes; })
        .catch((err) => { if (err.status === 401) lock("expire", { everywhere: false }); });
    }
  }
  for (const ev of ["pointerdown", "keydown", "wheel", "touchstart", "scroll"]) document.addEventListener(ev, activity, { capture: true, passive: true });
  let lastMove = 0;
  document.addEventListener("pointermove", () => { const t = Date.now(); if (t - lastMove > 1000) { lastMove = t; activity(); } }, { passive: true });
  setInterval(() => {
    if (unlocked && !ceremony && Date.now() - lastActivity > ((status && status.idle_minutes) || 5) * 60000) lock("inactivite", { everywhere: false });
  }, IDLE_CHECK_MS);

  // arrière-plan : onglet masqué, fenêtre réduite, écran verrouillé, page quittée
  document.addEventListener("visibilitychange", () => {
    if (!unlocked || ceremony) return;
    const delay = ((status && status.background_seconds) || 0) * 1000;
    if (document.visibilityState === "hidden") {
      if (!delay) { lock("arriere-plan", { everywhere: false }); return; }
      document.body.classList.add("prive");        // écran de confidentialité : rien de lisible en arrière-plan
      hiddenAt = Date.now();
      clearTimeout(bgTimer);
      bgTimer = setTimeout(() => lock("arriere-plan", { everywhere: false }), delay);
    } else {
      clearTimeout(bgTimer);
      if (hiddenAt && Date.now() - hiddenAt >= delay) { lock("arriere-plan", { everywhere: false }); return; }
      document.body.classList.remove("prive");
      hiddenAt = null;
    }
  });
  window.addEventListener("pagehide", () => { if (unlocked) lock("arriere-plan", { reload: false }); });
  window.addEventListener("pageshow", (e) => { if (e.persisted) location.reload(); });   // retour arrière : page neuve

  // les autres onglets voient tout de suite un verrouillage « partout » ou une session expirée
  setInterval(async () => {
    if (!unlocked || !token || document.visibilityState !== "visible") return;
    try {
      const r = await fetch("/api/verrou/session", { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" });
      if (r.status === 401) lock("expire", { everywhere: false });
    } catch { /* serveur arrêté : la prochaine action le dira */ }
  }, 15000);

  return {
    start(h) {
      hooks = { ...hooks, ...h };
      const note = recall();
      resume = note.resume || null;
      cover();
      return showLock(typeof note.message === "string" ? note.message : "");
    },
    lock,
    expired() { lock("expire", { everywhere: false }); },
    confirmBio,
    isUnlocked: () => unlocked,
    authHeader: () => (token ? { Authorization: `Bearer ${token}` } : {}),
    call,
    pad,
    pinProblem,
    enroll,
    bioSupport,
    httpsReady,
    httpsHere,
    recoveryHTML,
    status: () => status,
    setStatus(s) { if (s) status = s; },
    setResume(fn) { resume = fn; },
  };
})();
