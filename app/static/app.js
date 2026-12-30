"use strict";
const $ = (id) => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";
let state = { accounts: [], devices: [], scenes: [], boxes: [] };
let energy = {};
let view = "accueil";

// ---------- Outils ----------
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  setProps(node, props);
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}
function svg(tag, props = {}, ...children) {
  const node = document.createElementNS(SVG, tag);
  setProps(node, props);
  node.append(...children);
  return node;
}
function setProps(node, props) {
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (typeof v === "boolean" && !k.startsWith("aria-")) node.toggleAttribute(k, v);
    else if (v !== undefined && v !== null) node.setAttribute(k, v);
  }
}
async function api(path, body, method = "POST") {
  let r;
  try {
    r = await fetch(path, body === undefined && method === "POST" ? {} : {
      method, headers: { "Content-Type": "application/json", "X-Domotique": "1" },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch { throw new Error("L'application ne répond pas."); }
  if (r.status === 401) { location.replace("/connexion"); return new Promise(() => {}); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const first = Array.isArray(data.detail) ? data.detail[0] : null;
    const field = first && first.loc.findLast((part) => typeof part === "string");
    const text = first
      ? `${FIELD_NAMES[field] || field} : ${first.type === "value_error" ? first.msg.replace(/^Value error, /, "") : "valeur absente ou mal écrite"}.`
      : data.detail || `Erreur ${r.status}.`;
    throw Object.assign(new Error(text), { choices: data.choices });
  }
  return data;
}
const fmt = (n, digits = 1) => n.toLocaleString("fr-FR", { maximumFractionDigits: digits });
const kwh = (wh) => (wh === null || wh === undefined ? "–" : `${fmt(wh / 1000, wh < 1e5 ? 2 : wh < 1e6 ? 1 : 0)} kWh`);
const watts = (w) => `${fmt(w, Math.abs(w) < 100 ? 1 : 0)} W`;
function alertUser(message) {
  $("alert").textContent = message || "";
  $("alert").hidden = !message;
}
function icon(path) { return svg("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" }, svg("path", { d: path })); }

// Ne redessine un bloc que si ses données ont changé, et jamais pendant un appui.
const painted = new Map();
let pressing = false;
addEventListener("pointerdown", () => { pressing = true; });
for (const end of ["pointerup", "pointercancel"]) addEventListener(end, () => setTimeout(() => { pressing = false; render(); }, 60));
function paint(id, data, build) {
  const now = JSON.stringify(data);
  if (painted.get(id) === now) return;
  painted.set(id, now);
  const key = document.activeElement?.dataset?.key;
  $(id).replaceChildren(...build().filter(Boolean));
  if (key && !document.activeElement?.dataset?.key) document.querySelector(`[data-key="${CSS.escape(key)}"]`)?.focus();
}

// ---------- Actualisation ----------
let offline = false;
let energyAt = 0;
let refreshedAt = 0;
async function refresh() {
  refreshedAt = Date.now();
  try {
    const next = await api("/api/state");
    if (Date.now() - energyAt > 10000 && stage !== "photos") {
      energy = await api("/api/energy");
      energyAt = Date.now();
    }
    if (offline) { offline = false; alertUser(""); }
    if (state.version && next.version !== state.version && !recognition && !pending && view !== "programme" && !document.querySelector("dialog[open]:not(#veille)")) return location.reload();
    state = { ...next, version: state.version || next.version };
    render();
  } catch (e) { offline = true; alertUser(e.message); renderSleep(); }
}
function render() {
  if (pressing) return;
  noteChanges();
  if (stage === "photos") return;  // rien de tout cela n'est visible : la tablette se repose
  followShutters();
  renderTempoAlert();
  renderSleep();
  const trouble = state.accounts.filter((a) => a.status !== "ok");
  paint("links", trouble.map((a) => [a.label, a.status]), () => trouble.map((a) =>
    el("p", { class: "soft" }, el("span", { class: `dot ${a.status}` }), `${a.label} : ${STATUS[a.status].toLowerCase()}`)));
  if (SLIDES.includes(view)) { renderHome(); renderEnergy(); renderWeather(); }  // les deux sont visibles pendant le glissement
  else ({ compteur: renderMeter, programmes: renderPrograms, programme: renderEditor, appareils: renderDevices, reglages: renderSettings })[view]();
}
async function act(targets, action, value) {
  const list = Array.isArray(targets) ? targets : [targets];
  const risky = list.some((d) => d.kind === "gate" || d.kind === "lock") && !["stop", "lock"].includes(action);
  if (risky && !confirm(`${LABELS[action]} : ${list.map((d) => d.name).join(", ")} ?`)) { painted.clear(); return render(); }
  const early = setTimeout(refresh, 250);  // le trajet s'affiche sans attendre la réponse de la box
  try {
    await api("/api/command", { devices: list.map((d) => d.id), action, value });
    alertUser("");
  } catch (e) { clearTimeout(early); alertUser(e.message); painted.clear(); }
  setTimeout(refresh, 300);
}

// ---------- Appareils ----------
const LABELS = { open: "Ouvrir", stop: "Arrêter", close: "Fermer", my: "Position favorite", cycle: "Actionner", on: "Allumer", off: "Éteindre", lock: "Verrouiller", unlock: "Déverrouiller" };
const ICONS = {
  open: "M6 15l6-6 6 6", stop: "M8 8h8v8H8z", close: "M6 9l6 6 6-6",
  my: "M12 4l2.4 5 5.6.7-4.100 3.800 1.100 5.500-5-2.800-5 2.800 1.100-5.500L4 9.700 9.600 9z",
  light: "M9 18h6M10 21h4M8 14a6 6 0 1 1 8 0c-1 1-1 2-1 3H9c0-1 0-2-1-3z",
  switch: "M12 3v8M7 6a8 8 0 1 0 10 0",
  gate: "M3 21V8l9-4 9 4v13M7 21V11M12 21V10M17 21V11M3 15h18",
  lock: "M6 11h12v9H6zM9 11V7a3 3 0 0 1 6 0v4",
  sensor: "M12 14V5a2 2 0 1 0-4 0v9a4 4 0 1 0 4 0M16 6h3M16 10h3",
};
function describe(d) {
  const s = d.state, out = [];
  if (!d.available) return "Hors ligne";
  if (d.pending) return d.pending === "on" ? "Allumage en cours…" : "Extinction en cours…";
  if (d.notice) out.push(d.notice);
  if (d.motion?.way) out.push(d.motion.way === "open" ? "Ouverture…" : "Fermeture…");
  else if (s.moving) out.push("En mouvement");
  else if (d.kind === "cover" && s.position !== undefined) out.push(s.position === 0 ? "Fermé" : s.position === 100 ? "Ouvert" : "Entrouvert");
  else if (s.position !== undefined) out.push(s.position === 0 ? "Fermé" : s.position === 100 ? "Ouvert" : `Ouvert à ${s.position} %`);
  if (s.on !== undefined) out.push(s.on ? "Allumé" : "Éteint");
  if (s.on && s.brightness !== undefined) out.push(`${fmt(s.brightness, 0)} %`);
  if (s.locked !== undefined) out.push(s.locked ? "Verrouillé" : "Déverrouillé");
  if (s.contact !== undefined) out.push(s.contact === "closed" ? "Fermé" : s.contact === "open" ? "Ouvert" : s.contact);
  if (s.motion !== undefined) out.push(s.motion ? "Présence détectée" : "Aucune présence");
  if (s.temperature !== undefined) out.push(`${fmt(s.temperature)} °C`);
  if (s.humidity !== undefined) out.push(`${fmt(s.humidity)} % d'humidité`);
  if (s.luminance !== undefined) out.push(`${fmt(s.luminance, 0)} lux`);
  if (s.power !== undefined) out.push(watts(s.power));
  return out.join(", ") || (d.caps.length ? "Sans retour d'état" : "Aucune mesure");
}
function picture(d) {
  if (d.kind === "cover") {
    const known = d.state.position !== undefined;
    const slats = el("i");
    slats.style.height = `${known ? 100 - d.state.position : 50}%`;
    return el("div", { class: known ? "window" : "window unknown", "aria-hidden": "true" }, slats);
  }
  return el("div", { class: d.state.on && d.available ? "glyph lit" : "glyph" }, icon(ICONS[d.kind] || ICONS.switch));
}
function pad(d, actions) {
  return el("div", { class: "pad" }, ...actions.filter((a) => d.caps.includes(a)).map((a) => el("button", {
    type: "button", disabled: !d.available, title: LABELS[a], "aria-label": `${LABELS[a]} ${d.name}`,
    "data-key": `${d.id}/${a}`, onclick: () => act(d, a),
  }, icon(ICONS[a]))));
}
function toggle(d) {
  const box = el("input", {
    type: "checkbox", role: "switch", class: "switch", disabled: !d.available || Boolean(d.pending), "aria-label": d.name,
    "data-key": `${d.id}/toggle`, onchange: (e) => act(d, e.target.checked ? "on" : "off"),
  });
  box.checked = d.pending ? d.pending === "on" : d.state.on;
  return box;
}
function words(d, actions) {
  return el("div", { class: "row wide" }, ...actions.filter((a) => d.caps.includes(a)).map((a) => el("button", {
    type: "button", disabled: !d.available, "data-key": `${d.id}/${a}`, "aria-label": `${LABELS[a]} ${d.name}`,
    onclick: () => act(d, a),
  }, LABELS[a])));
}
function row(d) {
  const canToggle = d.caps.includes("on") && d.state.on !== undefined && d.kind !== "gate";
  const level = d.caps.includes("position") ? "position" : d.caps.includes("brightness") ? "brightness" : null;
  return el("div", { class: d.available ? "device" : "device off" },
    picture(d),
    el("div", {}, el("h3", {}, d.name), el("div", { class: "soft" }, describe(d))),
    canToggle ? toggle(d) : el("span"),
    (level || d.kind === "cover") && el("div", { class: "wide control" }, d.kind === "cover" && pad(d, ["open", "stop", "close", "my"]), level && slider(d, level)),
    d.kind !== "cover" && !canToggle && d.caps.length ? words(d, ["open", "stop", "close", "cycle", "on", "off", "lock", "unlock"]) : null);
}

// ---------- Écran 1 : la maison (TaHoma) ----------
const visible = () => state.devices.filter((d) => !d.hidden);
const ofShelly = (d) => state.boxes.some((b) => b.id === d.group);
const plural = (n, one, many) => `${n} ${n > 1 ? many : one}`;
// Icône d'après le nom ; à défaut, un triangle de lecture.
function sceneIcon(name) {
  const known = [[/matin|r[ée]veil/i, IDEAS.Matin.icon], [/soir/i, IDEAS.Soir.icon], [/nuit|dodo|coucher/i, IDEAS.Nuit.icon], [/d[ée]part|absen|sortie/i, IDEAS.Départ.icon], [/jour/i, SKY.sun]];
  return known.find(([word]) => word.test(name))?.[1] || "M8 5l11 7-11 7z";
}
const sectionHead = (title, ...actions) => el("div", { class: "section-head" }, el("h2", {}, title), el("div", { class: "row" }, ...actions.filter(Boolean)));
function renderHome() {
  const devices = visible().filter((d) => !ofShelly(d));
  const covers = devices.filter((d) => d.kind === "cover"), lights = devices.filter((d) => d.kind === "light" && d.state.on !== undefined);
  const others = devices.filter((d) => !covers.includes(d) && !lights.includes(d));
  const ready = covers.filter((d) => d.available), lit = lights.filter((d) => d.state.on && d.available);
  paint("quick", [state.scenes, devices.length > 0], () => (devices.length ? [
    el("div", { class: "scenes" }, ...state.scenes.map((s) => el("button", {
      type: "button", "data-key": s.id, "aria-label": `Lancer ${s.name}`, onclick: () => launch(s),
    }, icon(sceneIcon(s.name)), el("span", {}, s.name))),
    el("a", { href: "#programmes", class: "plain" }, state.scenes.length ? "Programmes" : "Créer un programme")),
  ] : []));
  renderClimate();
  // La barre avance à part : inutile de tout redessiner à chaque position.
  const still = covers.map((d) => ({ ...d, state: { ...d.state, position: undefined }, motion: undefined, text: describe(d) }));
  paint("rooms", [state.version, still, lights, others, state.accounts.map((a) => a.status), offline], () => {
    if (!state.version) return [];
    if (!state.accounts.length) return [welcome()];
    if (!devices.length) return [el("p", {}, state.accounts.some((a) => a.status === "connecting") ? "Connexion en cours." : "Aucun appareil à afficher. Vérifiez vos comptes dans Paramètres.")];
    return [el("div", { class: "house" },
      covers.length > 0 && el("section", { class: "panel" }, sectionHead("Volets",
        ready.length > 0 && el("button", { type: "button", "data-key": "all/open", onclick: () => act(ready, "open") }, "Tout ouvrir"),
        ready.length > 0 && el("button", { type: "button", "data-key": "all/close", onclick: () => act(ready, "close") }, "Tout fermer")), ...covers.map(coverItem)),
      lights.length + others.length > 0 && el("div", { class: "stack" },
        lights.length > 0 && el("section", { class: "panel" }, sectionHead("Lumières",
          el("button", { type: "button", "data-key": "all/off", disabled: !lit.length, onclick: () => act(lit, "off") }, "Tout éteindre")), ...lights.map(lightItem)),
        others.length > 0 && el("section", { class: "panel" }, sectionHead("Autres"), ...others.map(row))))];
  });
}
// Une sonde dont le nom évoque le dehors compte comme extérieure ; sinon, la météo de la commune.
const OUTDOOR = /ext[ée]rieur|dehors|jardin|terrasse|balcon/i;
const probes = () => visible().filter((d) => d.available && d.kind === "sensor" && d.state.temperature !== undefined);
function renderClimate() {
  const inside = probes().find((d) => !OUTDOOR.test(`${d.name} ${d.room}`)), outside = probes().find((d) => OUTDOOR.test(`${d.name} ${d.room}`));
  const out = outside?.state.temperature ?? state.weather?.temperature;
  const now = state.weather?.forecast?.now, [shape, words] = sky(now?.code, now?.day);
  const list = [
    (outside || state.weather) && [now ? SKY[shape] : null, out, outside ? outside.name : state.weather.place, now ? words : "Extérieur"],
    inside && [ICONS.sensor, inside.state.temperature, "Intérieur", inside.room || inside.name],
  ].filter(Boolean);
  paint("climate", [state.version, list, state.accounts.length > 0], () => (list.length ? list.map(([picture, v, title, text]) =>
    el("a", { class: "climate", href: "#meteo" }, picture && icon(picture), el("strong", {}, v === undefined || v === null ? "–" : `${fmt(v)}°`),
      el("span", {}, el("b", {}, title), el("small", {}, text))))
    : state.accounts.length ? [el("a", { href: "#meteo" }, "Afficher la météo")] : []));
}
const place = (d) => [d.room, describe(d)].filter(Boolean).join(" · ");
function ranged(node) {
  const fill = () => node.style.setProperty("--at", `${node.value}%`);
  node.addEventListener("input", fill);
  fill();
  return node;
}
function slider(d, level) {
  return ranged(el("input", {
    type: "range", min: 0, max: 100, step: 5, value: d.state[level] ?? 50, disabled: !d.available,
    "data-key": `${d.id}/range`, "aria-label": `${level === "position" ? "Ouverture" : "Luminosité"} ${d.name}`,
    onchange: (e) => act(d, level, Number(e.target.value)),
  }));
}
// Barre de fermeture : 0 % ouvert, 100 % fermé. Entre deux lectures du serveur elle avance seule, à la vitesse
// du volet ; un écart se rattrape en changeant légèrement d'allure, jamais par un saut.
const shutters = new Map();
let gliding = 0;
function followShutters() {
  const now = performance.now();
  for (const d of state.devices) {
    if (d.kind !== "cover" || d.state.position === undefined) continue;
    const s = shutters.get(d.id) || { shown: 100 - (d.motion ? d.motion.at : d.state.position) };
    s.aim = 100 - (d.motion ? d.motion.aim : d.state.position);
    const gap = Math.abs(s.aim - s.shown);
    s.speed = d.motion?.way ? gap / Math.max(d.motion.left, .5) : Math.max(gap / .8, 5);  // % par seconde
    shutters.set(d.id, s);
  }
  if (!gliding) gliding = requestAnimationFrame((t) => slide(t, now));
}
function slide(now, before) {
  let more = false;
  const step = Math.max(0, now - before) / 1000;
  for (const s of shutters.values()) {
    const gap = s.aim - s.shown;
    if (!gap) continue;
    s.shown = Math.abs(gap) <= s.speed * step ? s.aim : s.shown + Math.sign(gap) * s.speed * step;
    more ||= s.shown !== s.aim;
  }
  document.querySelectorAll(".closing").forEach(showClosing);
  gliding = more ? requestAnimationFrame((t) => slide(t, now)) : 0;
}
function showClosing(node) {
  const shown = shutters.get(node.dataset.id)?.shown ?? 0, text = `${Math.round(shown)} %`;
  node.querySelector("i").style.transform = `scaleX(${shown / 100})`;
  if (node.lastChild.textContent === text) return;
  node.lastChild.textContent = text;
  node.firstChild.setAttribute("aria-valuenow", Math.round(shown));
}
function closing(d) {
  const node = el("div", { class: "closing", "data-id": d.id },
    el("div", { class: "bar", role: "progressbar", "aria-valuemin": 0, "aria-valuemax": 100, "aria-label": `Fermeture ${d.name}` }, el("i")), el("span", {}));
  showClosing(node);
  return node;
}
function coverItem(d) {
  return el("div", { class: d.available ? "item cover" : "item cover off" },
    el("div", {}, el("h3", {}, d.name), el("div", { class: "soft" }, place(d))),
    d.state.position !== undefined ? closing(d) : el("span"),
    pad(d, ["open", "stop", "close", "my"]));
}
function lightItem(d) {
  const on = d.pending ? d.pending === "on" : d.state.on;
  return el("div", { class: `item light${d.available ? "" : " off"}` },
    el("label", { class: "lamp" }, picture({ ...d, state: { ...d.state, on } }), el("span", {}, el("strong", {}, d.name), el("span", { class: "soft" }, place(d))), toggle(d)),
    on && d.caps.includes("brightness") && slider(d, "brightness"));
}
function welcome() {
  return el("div", { class: "panel" },
    el("h2", {}, "Connectez votre maison"),
    el("p", {}, "Ajoutez votre compte TaHoma ou Shelly pour voir vos appareils ici."),
    el("div", { class: "row" },
      el("button", { type: "button", class: "primary", onclick: () => openAccount("tahoma") }, "Connecter TaHoma"),
      el("button", { type: "button", class: "primary", onclick: () => openAccount("shelly") }, "Connecter Shelly"),
      el("button", {
        type: "button", onclick: async () => {
          try { await api("/api/accounts", { type: "demo" }); } catch (e) { alertUser(e.message); }
          refresh();
        },
      }, "Essayer avec une maison fictive")));
}

// ---------- Énergie ----------
let chosen = null;  // compteur ouvert
let unit = "day";
let at = "";
let past = null;    // { key, bars, total, first, problem }
let pastAt = 0;
const UNITS = { day: "Jour", month: "Mois", year: "Année" };
const SIZES = { day: 10, month: 7, year: 4 };
const two = (n) => String(n).padStart(2, "0");
const iso = (d) => `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
const nowAt = (u = unit) => iso(new Date()).slice(0, SIZES[u]);
const link = (d) => `#compteur/${encodeURIComponent(d.id)}`;
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });

// ---------- Écran 2 : les tachymètres (Shelly) ----------
const gauges = () => visible().filter((d) => ofShelly(d) && d.state.power !== undefined);
function renderEnergy() {
  const list = gauges();
  drawDials("dials", list, true);
  renderTempo();
  // Un Shelly sans mesure de puissance n'a pas de cadran : on montre son panneau.
  const loose = boxesOf((b) => !list.some((d) => d.group === b.id));
  paint("loose", [loose, list.length, state.version], () => (loose.length ? loose.map(shellyPanel)
    : list.length || !state.version ? [] : [el("p", {}, "Aucun compteur Shelly. Ajoutez votre compte dans Paramètres.")]));
}
// ---------- Tempo ----------
const COLORS = { bleu: "Bleu", blanc: "Blanc", rouge: "Rouge" };
const tempoOn = () => localStorage.getItem("tempo") !== "no";
const dayName = (iso, options = { weekday: "long" }) => local(iso).toLocaleDateString("fr-FR", options);
function tempoDay(d, i) {
  const chance = d.chances?.[d.color], name = i === 0 ? "Aujourd'hui" : i === 1 ? "Demain" : dayName(d.date);
  const said = !d.color ? "couleur inconnue" : d.official ? `${COLORS[d.color]}, couleur officielle` : `prévision : ${Object.entries(d.chances).reverse().map(([c, v]) => `${COLORS[c].toLowerCase()} ${v} %`).join(", ")}`;
  const bar = d.chances && el("span", { class: "odds" }, ...Object.entries(d.chances).filter(([, v]) => v > 0).map(([c, v]) => { const part = el("i", { class: c }); part.style.flexGrow = v; return part; }));
  return el("li", { class: d.official ? "official" : "", title: said, "aria-label": `${name} : ${said}` },
    el("strong", {}, name), el("small", {}, dayName(d.date, { day: "numeric", month: "short" })),
    el("span", { class: `color ${d.color || "none"}` }, el("b", {}, d.color ? COLORS[d.color] : "?"), el("small", {}, d.official ? "Officiel" : chance === undefined ? "Pas de prévision" : `${chance} %`)),
    bar || el("span", { class: "odds empty" }));
}
function renderTempo() {
  const t = tempoOn() ? state.tempo : null;
  paint("tempo", [t], () => (t ? [el("section", { class: "panel" },
    el("div", { class: "section-head" }, el("h2", {}, "Tempo"),
      t.left && el("p", { class: "soft" }, `Reste cette saison : ${plural(t.left.rouge, "rouge", "rouges")}, ${plural(t.left.blanc, "blanc", "blancs")}, ${plural(t.left.bleu, "bleu", "bleus")}`)),
    el("ol", { class: "tempo" }, ...t.days.map(tempoDay)),
    el("p", { class: "soft credit" }, "Officiel : couleur publiée par RTE. Pourcentage : estimation de ", el("a", { href: "https://www.calendrier-tempo.fr", target: "_blank", rel: "noopener noreferrer" }, "calendrier-tempo.fr"), ", qui peut se tromper. Un jour Tempo va de 6 h à 6 h."))] : []));
}
// La veille d'un jour rouge officiel. Fermée, la bannière ne revient que pour un autre jour rouge.
function redTomorrow() {
  const next = tempoOn() && state.tempo?.days[1];
  return next && next.official && next.color === "rouge" && localStorage.getItem("tempo-seen") !== next.date ? next : null;
}
function renderTempoAlert() {
  const red = redTomorrow(), begun = red && red.date === iso(new Date());  // entre minuit et 6 h, « demain » est déjà là
  $("tempo-alert").hidden = !red;
  setText("veille-tempo", red ? (begun ? "Jour rouge à partir de 6 h" : "Demain : jour rouge") : "");
  $("veille-tempo").hidden = !red || stage !== "dials";
  paint("tempo-alert", [red?.date, begun], () => (red ? [
    svg("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" }, svg("path", { d: "M12 4L2.500 20h19zM12 10v5M12 17.500v.5" })),
    el("p", {}, el("strong", {}, begun ? "Jour rouge Tempo aujourd'hui, à partir de 6 h" : `Demain, ${dayName(red.date, { weekday: "long", day: "numeric", month: "long" })} : jour rouge Tempo`),
      el("span", {}, "L'électricité coûtera beaucoup plus cher de 6 h à 22 h. Décalez les machines, le four et la recharge.")),
    el("button", { type: "button", "aria-label": "Fermer l'alerte Tempo", onclick: () => { localStorage.setItem("tempo-seen", red.date); render(); } }, "Fermer")] : []));
}
const boxesOf = (keep) => state.boxes.filter(keep).map((b) => ({
  ...b, uptime: Math.floor((b.uptime || 0) / 60) * 60, channels: visible().filter((d) => d.group === b.id).map((d) => ({ ...d, measured: undefined })),
})).filter((b) => b.channels.length);
function freshness(d) {
  if (!d.available) return d.measured ? `Injoignable depuis ${clock(d.measured)}` : "Injoignable";
  if (!d.measured) return "En direct";
  const age = Math.max(0, Math.round(Date.now() / 1000 - d.measured));
  return age < 5 ? "Mesuré à l'instant" : age < 90 ? `Mesuré il y a ${Math.floor(age / 5) * 5} s` : `Mesuré il y a ${duration(age)}`;
}
const SCALE = 8000;  // watts, en bout de cadran
const SWEEP = 270;
function makeDial() {
  const text = (content, props) => { const t = svg("text", props); t.textContent = content; return t; };
  const spot = (share, r) => { const a = (share * SWEEP - 225) * Math.PI / 180; return [150 + r * Math.cos(a), 150 + r * Math.sin(a)].map((n) => n.toFixed(1)); };
  const arc = `M${spot(0, 126).join(" ")}A126 126 0 1 1 ${spot(1, 126).join(" ")}`;
  const level = svg("path", { class: "level", d: arc, pathLength: 100 });
  const needle = svg("path", { class: "needle", d: "M146 150L148.800 52H151.200L154 150Z" });
  const value = text("", { class: "dial-value", x: 150, y: 228 });
  const node = svg("svg", { class: "dial", viewBox: "10 12 280 240", role: "img" }, svg("path", { class: "track", d: arc }), level);
  const small = SCALE / 1000 * 5;
  for (let i = 0; i <= small; i++) {
    const main = i % 5 === 0, [x1, y1] = spot(i / small, 114), [x2, y2] = spot(i / small, main ? 101 : 108);
    node.append(svg("line", { class: main ? "tick main" : "tick", x1, y1, x2, y2 }));
    if (main) { const [x, y] = spot(i / small, 85); node.append(text(fmt(i / small * SCALE / 1000), { class: "dial-mark", x, y: Number(y) + 5 })); }
  }
  node.append(text("kW", { class: "dial-mark", x: 150, y: 118 }), needle, svg("circle", { class: "hub", cx: 150, cy: 150, r: 11 }),
    value, text("watts", { class: "dial-unit", x: 150, y: 246 }));
  return { node, set(d) {
    const share = Math.min(1, Math.abs(d.state.power) / SCALE);
    needle.style.transform = `rotate(${share * SWEEP - 135}deg)`;
    level.style.strokeDasharray = `${share * 100} 200`;
    value.textContent = fmt(d.state.power, 0);
    node.setAttribute("aria-label", `${d.name} : ${watts(d.state.power)}, sur une échelle de ${fmt(SCALE / 1000)} kW`);
  } };
}
// Les cadrans restent en place d'une mesure à l'autre : l'aiguille se déplace au lieu de sauter.
const drawn = new Map();
function drawDials(place, list, linked) {
  const today = tempoOn() && state.tempo?.days[0];
  $(place).dataset.tempo = today && today.official ? today.color : "";  // couleurs dans style.css
  const shape = JSON.stringify(list.map((d) => d.id));
  let set = drawn.get(place);
  if (set?.shape !== shape) {
    set = { shape, items: list.map((d) => {
      const dial = makeDial(), name = el("h2"), note = el("p", { class: "soft fresh" });
      return { dial, name, note, node: el(linked ? "a" : "div", { class: "tacho", href: linked ? link(d) : undefined, "data-key": linked ? `meter/${d.id}` : undefined }, name, dial.node, note) };
    }) };
    drawn.set(place, set);
    $(place).replaceChildren(...set.items.map((x) => x.node));
  }
  set.items.forEach(({ dial, name, note, node }, i) => {
    const d = list[i], live = d.available && !offline;
    dial.set(d);
    name.textContent = d.name;
    note.textContent = offline ? "Application injoignable" : !live ? freshness(d) : place === "dials" ? `Aujourd'hui : ${kwh(energy[d.id]?.today)}` : place === "meter-dial" ? freshness(d) : "";
    node.classList.toggle("stale", !live);
  });
}
function index(d) {
  if (d.state.energy === undefined) return null;
  const [whole, part] = (d.state.energy / 1000).toFixed(2).split(".");
  return el("div", { class: "index", role: "img", "aria-label": `Index du compteur : ${kwh(d.state.energy)}` },
    ...[...whole.padStart(6, "0")].map((c) => el("b", {}, c)), el("span", {}, ","), ...[...part].map((c) => el("b", { class: "part" }, c)), el("span", {}, "kWh"));
}
function totals(d) {
  const r = energy[d.id];
  return r && d.state.energy !== undefined && el("div", { class: "totals" }, ...[["Aujourd'hui", r.today], ["Hier", r.yesterday], ["Ce mois-ci", r.month]].map(([k, v]) =>
    el("div", {}, el("span", {}, k), el("strong", {}, kwh(v)))));
}

// ---------- Un compteur et son historique ----------
function renderMeter() {
  const d = state.devices.find((x) => x.id === chosen);
  $("title").textContent = d?.name || "Compteur";
  drawDials("meter-dial", d && d.state.power !== undefined ? [d] : [], false);
  paint("meter-index", [d?.state.energy], () => [d && index(d)]);
  paint("meter-facts", [state.version, d && { ...d, measured: 0 }, energy[chosen], state.accounts.length], () => (d
    ? [el("h2", {}, "Mesures"), totals(d), spark(energy[d.id]?.live || []), facts(measures(d))]
    : [el("p", {}, !state.version ? "Connexion en cours." : "Compteur introuvable pour l'instant.")]));
  if (!d) return;
  if (past?.key !== `${chosen}|${unit}|${at}` || (at === nowAt() && Date.now() - pastAt > 60000)) loadPast();
  paint("history", [d.name, chosen, unit, at, past, innerWidth, nowAt("day")], () => [historyPanel(d)]);
  const boxes = boxesOf((b) => b.id === d.group);
  paint("meter-box", boxes, () => boxes.map(shellyPanel));
}
let loading = "";
async function loadPast() {
  const key = `${chosen}|${unit}|${at}`;
  if (loading === key) return;
  loading = key;
  let next;
  try { next = await api(`/api/history?${new URLSearchParams({ id: chosen, unit, at })}`); }
  catch (e) { next = { bars: [], total: null, first: past?.first, problem: e.message }; }
  if (loading === key) loading = "";
  if (key !== `${chosen}|${unit}|${at}`) return;  // on a changé de période entre-temps
  past = { ...next, key };
  pastAt = Date.now();
  if (view === "compteur") render();
}
function move(step) {
  const d = local(at);
  if (unit === "day") d.setDate(d.getDate() + step);
  else if (unit === "month") d.setMonth(d.getMonth() + step);
  else d.setFullYear(d.getFullYear() + step);
  at = iso(d).slice(0, SIZES[unit]);
  pressing = false;
  render();
}
function pickUnit(next) {
  // On reste sur la période regardée (sa fin, si l'on détaille) ; la période en cours ramène à aujourd'hui.
  const end = at.length === 4 ? `${at}-12-31` : at.length === 7 ? iso(new Date(+at.slice(0, 4), +at.slice(5), 0)) : at;
  at = nowAt("day").startsWith(at) ? nowAt(next) : end.slice(0, SIZES[next]);
  unit = next;
}
function choice(options, current, pick, label) {
  return el("div", { class: "choice", role: "group", "aria-label": label }, ...options.map(([id, text]) =>
    el("button", { type: "button", "aria-pressed": String(id === current), "data-key": `choice/${id}`, onclick: () => { pick(id); pressing = false; render(); } }, text)));
}
const local = (label) => new Date(label.length === 4 ? `${label}-01-01T00:00` : label.length === 7 ? `${label}-01T00:00` : label.length === 10 ? `${label}T00:00` : `${label}:00`);
function bucketName(label, long) {
  const d = local(label);
  if (unit === "day") return long ? `${d.getHours()} h à ${(d.getHours() + 1) % 24} h` : `${d.getHours()} h`;
  if (unit === "month") return d.toLocaleDateString("fr-FR", long ? { weekday: "long", day: "numeric", month: "long" } : { day: "numeric" });
  return d.toLocaleDateString("fr-FR", long ? { month: "long", year: "numeric" } : { month: "short" });
}
function periodName() {
  if (unit === "year") return at;
  return local(at).toLocaleDateString("fr-FR", unit === "day" ? { weekday: "long", day: "numeric", month: "long", year: "numeric" } : { month: "long", year: "numeric" });
}
function historyPanel(d) {
  const ready = past?.key === `${chosen}|${unit}|${at}`;
  const seen = ready ? past.bars.filter(([, v]) => v !== null) : [];
  const arrow = (step, label, path, disabled) => el("button", { type: "button", class: "arrow", "aria-label": label, title: label, disabled, "data-key": `move/${step}`, onclick: () => move(step) }, icon(path));
  const start = past?.first;
  return el("div", { class: "panel" },
    el("div", { class: "toolbar" }, el("h2", {}, "Historique"), choice(Object.entries(UNITS), unit, pickUnit, "Période")),
    el("div", { class: "toolbar" },
      el("div", { class: "period" }, arrow(-1, "Période précédente", "M15 5l-7 7 7 7", Boolean(start) && at <= `${start}-01`.slice(0, at.length)),
        el("strong", { "aria-live": "polite" }, periodName()), arrow(1, "Période suivante", "M9 5l7 7-7 7", at >= nowAt())),
      el("span", { class: "big" }, ready ? kwh(past.total) : "…")),
    ready && past.problem && el("p", { class: "error" }, `Historique Shelly indisponible : ${past.problem}`),
    !ready ? el("p", { class: "soft waiting" }, "Lecture de l'historique…")
      : seen.length ? barChart(past.bars, d.name) : el("p", { class: "soft waiting" }, "Aucune mesure enregistrée sur cette période."),
    seen.length ? el("details", {}, el("summary", {}, "Voir les chiffres"), el("div", { class: "scroll" }, el("table", {},
      el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "Période"), el("th", { scope: "col" }, "Énergie"))),
      el("tbody", {}, ...seen.map(([k, v]) => el("tr", {}, el("td", {}, bucketName(k, true)), el("td", {}, kwh(v)))))))) : null,
    start && el("p", { class: "soft foot" }, `Mesures disponibles depuis ${local(start).toLocaleDateString("fr-FR", { month: "long", year: "numeric" })}.`));
}
function niceStep(max) {
  const raw = max / 4, unit = 10 ** Math.floor(Math.log10(raw));
  return [1, 2, 2.5, 5, 10].map((m) => m * unit).find((s) => s >= raw);
}
function barChart(data, name) {
  const panel = Math.max(270, $("compteur").clientWidth - 38);
  const height = 230, left = 46, bottom = 26, top = 26, plot = height - top - bottom;
  const max = Math.max(...data.map(([, v]) => v || 0)) / 1000 || 0.01;
  const step = niceStep(max), limit = Math.ceil(max / step - 1e-9) * step;
  const band = (panel - left) / data.length, width = Math.min(24, band - 2);
  const y = (v) => top + plot * (1 - v / limit);
  const chart = svg("svg", { viewBox: `0 0 ${panel} ${height}`, height, role: "img", tabindex: 0, "aria-label": `Consommation de ${name} en kWh, ${periodName()}. Flèches gauche et droite pour parcourir.` });
  const text = (content, props) => { const t = svg("text", props); t.textContent = content; return t; };
  for (let v = 0; v <= limit + step / 2; v += step) {
    chart.append(svg("line", { class: v ? "grid" : "axis", x1: left, x2: panel, y1: y(v), y2: y(v) }),
      text(fmt(v, 3), { x: left - 8, y: y(v) + 4, "text-anchor": "end" }));
  }
  chart.append(text("kWh", { x: 0, y: 10 }));
  const every = Math.ceil(data.length / Math.max(2, Math.floor((panel - left) / 62)));
  const tip = el("div", { class: "tip", hidden: true });
  const bands = data.map(([label, wh], i) => {
    const x = left + band * i, h = plot * ((wh || 0) / 1000 / limit), r = Math.min(4, h, width / 2);
    if (h > 0) {
      const a = x + (band - width) / 2, b = a + width, t = top + plot - h, base = top + plot;
      chart.append(svg("path", { class: "bar", d: `M${a} ${base}V${t + r}Q${a} ${t} ${a + r} ${t}H${b - r}Q${b} ${t} ${b} ${t + r}V${base}Z` }));
    }
    if (i % every === 0) chart.append(text(bucketName(label), { x: x + band / 2, y: height - 6, "text-anchor": "middle" }));
    return svg("rect", { class: "hover", x, y: top, width: band, height: plot });
  });
  chart.append(...bands);
  let current = -1;
  const point = (i) => {
    bands[current]?.classList.remove("on");
    current = i;
    tip.hidden = i < 0;
    if (i < 0) return;
    bands[i].classList.add("on");
    const [label, wh] = data[i];
    const clockNow = `${nowAt("day")}T${two(new Date().getHours())}`.slice(0, label.length);
    tip.replaceChildren(el("strong", {}, wh !== null ? kwh(wh) : label > clockNow ? "À venir" : "Pas de mesure"), bucketName(label, true) + (label === clockNow ? " (en cours)" : ""));
    tip.style.left = `${Math.min(Math.max(left + band * (i + 0.5), 95), panel - 95)}px`;
  };
  chart.addEventListener("pointermove", (e) => {
    const box = chart.getBoundingClientRect();
    const i = Math.floor(((e.clientX - box.left) * panel / box.width - left) / band);
    point(i >= 0 && i < data.length ? i : -1);
  });
  chart.addEventListener("pointerleave", () => point(-1));
  chart.addEventListener("blur", () => point(-1));
  chart.addEventListener("keydown", (e) => {
    const move = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (!move) return;
    e.preventDefault();
    point(current < 0 ? 0 : Math.min(data.length - 1, Math.max(0, current + move)));
  });
  return el("div", { class: "chart" }, chart, tip);
}
function duration(seconds) {
  const d = Math.floor(seconds / 86400), h = Math.floor(seconds / 3600) % 24, m = Math.floor(seconds / 60) % 60;
  return d ? `${d} j ${h} h` : h ? `${h} h${m ? ` ${m} min` : ""}` : `${m} min`;
}
function facts(list) {
  return el("dl", {}, ...list.filter(([, v]) => v !== undefined && v !== null && v !== false).flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v)]));
}
const amount = (v, u, digits = 1) => (v === undefined ? undefined : `${fmt(v, digits)} ${u}`);
function shellyPanel(b) {
  const signal = b.wifi === undefined ? undefined : `${b.wifi >= -60 ? "Très bon" : b.wifi >= -70 ? "Bon" : b.wifi >= -80 ? "Moyen" : "Faible"} (${b.wifi} dBm)`;
  return el("div", { class: "shelly" },
    el("div", { class: "panel" }, drawBox(b), el("h2", {}, b.name), facts([
      ["État", b.online ? "En ligne" : "Hors ligne"], ["Modèle", b.model !== b.name && b.model], ["Signal Wi-Fi", signal],
      ["Cloud Shelly", b.cloud === undefined ? undefined : b.cloud ? "Connecté" : "Non connecté"],
      ["En marche depuis", b.uptime && duration(b.uptime)],
      ["Redémarrages sur 24 h", b.reboots?.length ? `${b.reboots.length}, dernier à ${clock(b.reboots.at(-1))}` : undefined],
      ["Température", b.chip !== undefined && `${fmt(b.chip)} °C${b.overheat ? ", surchauffe" : ""}`],
      ["Micrologiciel", b.firmware], ["Mise à jour", b.update ? `${b.update} disponible` : b.firmware && "À jour"],
    ])),
    el("div", { class: "meters" }, ...b.channels.filter((c) => c.caps.length || c.state.power === undefined).map((c) => (c.caps.length ? output(c) : meter(c)))));
}
function measures(c) {
  const s = c.state;
  return [
    ["Tension", amount(s.voltage, "V")], ["Intensité", amount(s.current, "A", 2)],
    ["Facteur de puissance", s.pf === undefined ? undefined : fmt(s.pf, 2)],
    ["Puissance apparente", amount(s.apparent, "VA", 0)], ["Puissance réactive", amount(s.reactive, "var", 0)],
    ["Fréquence", amount(s.freq, "Hz")],
    ["Compteur total", s.energy !== undefined ? kwh(s.energy) : undefined],
    ["Énergie renvoyée au réseau", s.returned !== undefined ? kwh(s.returned) : undefined],
  ];
}
function reading(c) {
  return [
    c.state.power !== undefined && el("div", { class: "watts" }, el("div", { class: "big" }, watts(c.state.power)), spark(energy[c.id]?.live || [])),
    totals(c),
    c.state.energy !== undefined && el("p", {}, el("a", { href: link(c) }, "Voir l'historique")),
  ];
}
function meter(c) {
  return el("div", { class: "panel" }, el("h3", {}, c.name), facts([["Mesure", describe(c)]]));
}
function output(c) {
  const s = c.state;
  return el("div", { class: s.power === undefined ? "panel relay" : "panel" },
    el("div", { class: "head" }, el("div", {}, el("h3", {}, c.name), el("p", { class: "soft" }, describe(c))),
      c.kind === "cover" ? pad(c, ["open", "stop", "close"]) : s.on !== undefined && c.kind !== "gate" ? toggle(c) : words(c, ["on", "off"])),
    ...reading(c),
    facts([...measures(c),
      ["Programmation", s.schedule && el("div", {}, ...s.schedule.map((x) => el("div", {}, x)))],
      ["Arrêt automatique", s.auto_off && `Après ${duration(s.auto_off)}`],
      ["Marche automatique", s.auto_on && `Après ${duration(s.auto_on)}`],
      ["Minuterie", s.timer && `Encore ${duration(s.timer)}`], ["Alerte", s.overpower && "Surcharge détectée"],
      ["Charge maximale du relais", s.max_amps && `${s.max_amps} A, contacteur uniquement`]]));
}
function spark(live) {
  const from = live[0]?.[0], span = live.length && live[live.length - 1][0] - from;
  if (!(span >= 120)) return null;
  const max = Math.max(...live.map((p) => p[1]), 1), min = Math.min(0, ...live.map((p) => p[1]));
  const d = live.map(([t, w], i) => `${i ? "L" : "M"}${((t - from) / span * 200).toFixed(1)} ${(42 - (w - min) / (max - min) * 40).toFixed(1)}`).join("");
  return el("div", { class: "spark" },
    svg("svg", { viewBox: "0 0 200 44", preserveAspectRatio: "none", role: "img", "aria-label": `Puissance sur ${duration(span)}, maximum ${watts(max)}` }, svg("path", { d })),
    el("small", {}, `${duration(span)}, max ${watts(max)}`));
}
function drawBox(b) {
  const label = (content, props) => { const t = svg("text", props); t.textContent = content; return t; };
  const live = (c) => c.available && (c.state.on || c.state.moving || (c.kind === "meter" && Math.abs(c.state.power) > 1));
  const clamps = b.channels.filter((c) => c.id.includes("/emeter/") || c.kind === "meter").slice(0, 3);
  const lines = b.channels.slice(0, 4);
  const height = 78 + lines.length * 30, down = clamps.length ? 70 : 10;
  const g = svg("svg", { class: "drawing", viewBox: `0 0 230 ${height + down}`, role: "img", "aria-label": `Boîtier ${b.name}` });
  clamps.forEach((c, i) => {
    const x = 115 + (i - (clamps.length - 1) / 2) * 72, y = height + 38;
    g.append(svg("path", { class: "cable", d: `M${x} ${height}V${y - 16}` }), svg("line", { class: "mains", x1: x - 30, x2: x + 30, y1: y, y2: y }));
    if (live(c)) g.append(svg("line", { class: "flow", x1: x - 30, x2: x + 30, y1: y, y2: y }));
    g.append(svg("circle", { class: "clamp", cx: x, cy: y, r: 13 }));
  });
  g.append(svg("rect", { class: "shell", x: 8, y: 4, width: 214, height: height - 4, rx: 24 }),
    svg("circle", { class: b.online ? "led net" : "led", cx: 34, cy: 30, r: 5 }),
    label("Shelly", { class: "d-brand", x: 115, y: 36 }),
    svg("rect", { class: "screen", x: 20, y: 52, width: 190, height: lines.length * 30 + 8, rx: 8 }));
  lines.forEach((c, i) => {
    const y = 76 + i * 30;
    const short = c.name.length > 15 ? `${c.name.slice(0, 14)}…` : c.name;
    const value = c.state.power !== undefined ? watts(c.state.power) : c.state.on !== undefined ? (c.state.on ? "Marche" : "Arrêt") : "";
    g.append(svg("circle", { class: live(c) ? "led live" : "led", cx: 33, cy: y - 5, r: 4 }),
      label(short, { class: "d-name", x: 44, y: y - 1 }), label(value, { class: "d-value", x: 202, y }));
  });
  return g;
}

// ---------- Programmes ----------
const DAYS = ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"];
const usable = () => visible().filter((d) => ["cover", "light", "switch"].includes(d.kind) && d.caps.length);
// Idées de départ : pour chacune, l'action par type d'appareil.
const IDEAS = {
  Matin: { cover: "open", time: "07:30", text: "Ouvre les volets", icon: "M4 18h16M7 18a5 5 0 0 1 10 0M12 5v3M5 10l1.5 1.5M19 10l-1.5 1.5" },
  Soir: { cover: "close", light: "on", time: "19:00", text: "Ferme les volets, allume", icon: "M9 18h6M10 21h4M8 14a6 6 0 1 1 8 0c-1 1-1 2-1 3H9c0-1 0-2-1-3z" },
  Nuit: { cover: "close", light: "off", time: "22:30", text: "Ferme et éteint tout", icon: "M20 14a8 8 0 1 1-10-10 6.5 6.5 0 0 0 10 10z" },
  Départ: { cover: "close", light: "off", text: "Ferme et éteint, à la demande", icon: "M5 21V4h9v17M3 21h18M11 12.5v.1M14 7l5 1v13" },
  Autre: { text: "Partir de zéro", icon: "M12 5v14M5 12h14" },
};
const OPTIONS = {
  open: "Ouvrir", "position/75": "Ouvrir à 75 %", "position/50": "Ouvrir à 50 %", "position/25": "Ouvrir à 25 %", close: "Fermer", my: "Position favorite",
  on: "Allumer", "brightness/75": "Allumer à 75 %", "brightness/50": "Allumer à 50 %", "brightness/25": "Allumer à 25 %", off: "Éteindre",
};
const code = (s) => (s.value === null || s.value === undefined ? s.action : `${s.action}/${s.value}`);
const optionName = (key) => OPTIONS[key] || (key.startsWith("position/") ? `Ouvrir à ${key.slice(9)} %` : `Allumer à ${key.slice(11)} %`);
function whenText(p) {
  if (!p.time) return "Lancement manuel";
  const days = [...p.days].sort(), all = days.join("");
  return `${p.time.replace(":", " h ")}, ${all === "0123456" ? "tous les jours" : all === "01234" ? "en semaine" : all === "56" ? "le week-end" : days.map((d) => DAYS[d].toLowerCase()).join(", ")}`;
}
function summary(p) {
  const groups = new Map();
  for (const s of p.steps) {
    const name = state.devices.find((d) => d.id === s.device)?.name || "appareil absent";
    groups.set(code(s), [...(groups.get(code(s)) || []), name]);
  }
  return [...groups].map(([key, names]) => el("div", {}, el("strong", {}, `${optionName(key)} : `), names.join(", ")));
}
function renderPrograms() {
  paint("program-new", [1], () => Object.entries(IDEAS).map(([name, idea]) =>
    el("a", { class: "idea", href: `#programme/nouveau-${encodeURIComponent(name)}` }, icon(idea.icon), el("strong", {}, name), el("span", { class: "soft" }, idea.text))));
  paint("program-list", [state.version, state.programs, state.devices.map((d) => [d.id, d.name])], () => (state.programs?.length ? state.programs.map((p) =>
    el("div", { class: "panel tile" },
      el("div", {}, el("h3", {}, p.name), el("p", { class: "soft" }, whenText(p))),
      el("div", { class: "steps" }, ...summary(p)),
      p.last?.problem && el("p", { class: "error" }, `À ${clock(p.last.at)} : ${p.last.problem}`),
      el("div", { class: "row" },
        el("button", { type: "button", class: "primary", "data-key": `run/${p.id}`, onclick: () => launch({ id: `prog:${p.id}`, name: p.name }) }, "Lancer"),
        el("a", { href: `#programme/${p.id}`, class: "plain", "data-key": `program/${p.id}`, "aria-label": `Modifier ${p.name}` }, "Modifier"))))
    : [el("p", { class: "soft" }, "Aucun programme pour l'instant. Touchez un modèle, il est déjà rempli.")]));
}

// ---------- Création et modification d'un programme ----------
let draft = null;
let wanted = "";
function openEditor(id) { wanted = id; draft = null; $("programme").replaceChildren(); painted.delete("programme"); }
function makeDraft() {
  const idea = wanted.startsWith("nouveau-") ? wanted.slice(8) : null, start = IDEAS[idea] || {};
  const p = idea === null ? state.programs.find((x) => x.id === wanted) : null;
  if (idea === null && !p) return null;
  const devices = usable(), picks = {};
  for (const d of devices) {
    const step = p?.steps.find((x) => x.device === d.id);
    picks[d.id] = p ? (step ? code(step) : "") : d.caps.includes(start[d.kind]) ? start[d.kind] : "";
  }
  return {
    id: p?.id || "", name: p?.name || (idea === "Autre" ? "" : idea), picks, error: "", busy: false,
    auto: Boolean(p?.time), time: p?.time || start.time || "08:00", days: p?.time ? [...p.days] : [0, 1, 2, 3, 4, 5, 6],
    absent: (p?.steps || []).filter((x) => !devices.some((d) => d.id === x.device)),
  };
}
const SHORT = { "": "Ignorer", open: "Ouvrir", "position/50": "Mi-ouvert", close: "Fermer", my: "Favori", on: "Allumer", "brightness/50": "50 %", off: "Éteindre" };
function renderEditor() {
  if (!state.version) return;
  draft ||= makeDraft();
  $("title").textContent = !draft ? "Programme" : draft.id ? "Modifier le programme" : "Nouveau programme";
  const devices = usable();
  // Le nom et l'heure ne redessinent rien, pour ne pas gêner la saisie.
  paint("programme", [draft && { ...draft, name: 0, time: 0 }, devices.map((d) => [d.id, d.name, d.room])], () => {
    if (!draft) return [el("p", {}, "Ce programme n'existe plus."), el("a", { class: "back", href: "#programmes" }, "Retour aux programmes")];
    return [el("form", { class: "editor", onsubmit: saveDraft },
      el("div", { class: "editor-main" }, ...[["cover", "Volets"], ["light", "Lumières"], ["switch", "Prises et relais"]].map(([kind, title]) => deviceGroup(title, devices.filter((d) => d.kind === kind)))),
      el("div", { class: "editor-side" }, nameAndTime(),
        draft.error && el("p", { class: "error boxed", role: "alert" }, draft.error),
        el("button", { class: "primary large", disabled: draft.busy, "data-key": "save" }, draft.busy ? "Enregistrement" : "Enregistrer"),
        el("div", { class: "row split" },
          el("a", { class: "plain", href: "#programmes" }, "Annuler"),
          draft.id && el("button", { type: "button", onclick: removeDraft }, "Supprimer"))))];
  });
}
function change(values) { pressing = false; Object.assign(draft, { error: "" }, values); render(); }
function segments(options, current, pick, label, key) {
  return el("div", { class: "segments", role: "group", "aria-label": label }, ...options.map(([value, text]) =>
    el("button", { type: "button", "aria-pressed": String(value === current), "data-key": `${key}/${value}`, onclick: () => pick(value) }, text)));
}
function deviceGroup(title, list) {
  if (!list.length) return null;
  const optionsOf = (d) => ["", ...Object.keys(SHORT).filter((k) => k && d.caps.includes(k.split("/")[0]))];
  const shared = optionsOf(list[0]).filter((k) => !k.includes("/") && k !== "my" && list.every((d) => optionsOf(d).includes(k)));
  const all = shared.find((k) => list.every((d) => draft.picks[d.id] === k));
  return el("section", { class: "panel" },
    el("div", { class: "group-head" }, el("h2", {}, title),
      list.length > 1 && list[0].kind !== "switch" && segments(shared.map((k) => [k, SHORT[k]]), all, (k) => change({ picks: { ...draft.picks, ...Object.fromEntries(list.map((d) => [d.id, k])) } }), `Tous : ${title}`, `all/${title}`)),
    ...list.map((d) => {
      const keys = optionsOf(d), now = draft.picks[d.id];
      if (now && !keys.includes(now)) keys.push(now);  // une valeur précise reprise de la maison
      return el("div", { class: now ? "choice-row" : "choice-row idle" },
        el("div", {}, el("strong", {}, d.name), el("span", { class: "soft" }, d.room || KINDS[d.kind])),
        segments(keys.map((k) => [k, SHORT[k] || `${k.split("/")[1]} %`]), now, (k) => change({ picks: { ...draft.picks, [d.id]: k } }), d.name, d.id));
    }));
}
function nameAndTime() {
  const quick = [["0123456", "Tous"], ["01234", "Semaine"], ["56", "Week-end"]];
  return el("div", { class: "panel" },
    el("label", {}, "Nom du programme", el("input", { name: "name", value: draft.name, maxlength: 40, autocomplete: "off", placeholder: "Exemple : Cinéma", "data-key": "name", oninput: (e) => { draft.name = e.target.value; } })),
    el("button", { type: "button", class: "wide-button", onclick: copyHouse }, "Copier l'état actuel de la maison"),
    el("h2", {}, "Quand ?"),
    segments([[false, "À la demande"], [true, "Automatique"]], draft.auto, (auto) => change({ auto }), "Lancement", "auto"),
    draft.auto && el("div", { class: "timing" },
      el("input", { type: "time", class: "hour", value: draft.time, required: true, "aria-label": "Heure", "data-key": "time", oninput: (e) => { draft.time = e.target.value; } }),
      el("div", { class: "days", role: "group", "aria-label": "Jours" }, ...DAYS.map((name, i) => el("button", {
        type: "button", "aria-pressed": String(draft.days.includes(i)), "aria-label": name, "data-key": `day/${i}`,
        onclick: () => change({ days: draft.days.includes(i) ? draft.days.filter((x) => x !== i) : [...draft.days, i].sort() }),
      }, name[0]))),
      segments(quick, draft.days.join(""), (k) => change({ days: [...k].map(Number) }), "Raccourcis", "quick")),
    !draft.auto && el("p", { class: "soft hint" }, "Lancez-le d'une touche sur l'écran Maison, ou à la voix par son nom."));
}
function copyHouse() {
  const picks = { ...draft.picks };
  for (const d of usable()) {
    if (ofShelly(d) && d.kind === "switch") continue;  // un relais (ballon…) ne se règle que volontairement
    const s = d.state, level = d.kind === "cover" ? "position" : "brightness";
    const key = d.kind === "cover" ? (s.position === undefined ? "" : s.position === 100 ? "open" : s.position === 0 ? "close" : `position/${s.position}`)
      : s.on === undefined ? "" : !s.on ? "off" : d.caps.includes("brightness") && s.brightness ? `brightness/${Math.round(s.brightness)}` : "on";
    picks[d.id] = key.includes("/") && !d.caps.includes(level) ? "" : key;
  }
  change({ picks });
}
async function saveDraft(e) {
  e.preventDefault();
  const steps = Object.entries(draft.picks).filter(([, k]) => k).map(([device, k]) => {
    const [action, value] = k.split("/");
    return { device, action, value: value === undefined ? null : Number(value) };
  });
  const problem = !draft.name.trim() ? "Donnez un nom au programme." : !steps.length && !draft.absent.length ? "Choisissez une action pour au moins un appareil."
    : draft.auto && !draft.days.length ? "Choisissez au moins un jour." : draft.auto && !draft.time ? "Choisissez une heure." : "";
  if (problem) return change({ error: problem });
  change({ busy: true });
  const mine = draft;
  try {
    await api("/api/programs", { id: draft.id, name: draft.name, steps: [...steps, ...draft.absent], time: draft.auto ? draft.time : null, days: draft.auto ? draft.days : [] });
    reply("Programme enregistré.");
    if (draft === mine) location.hash = "programmes";
    refresh();
  } catch (err) { if (draft === mine) change({ busy: false, error: err.message }); }
}
async function removeDraft() {
  if (!confirm(`Supprimer le programme ${draft.name} ?`)) return;
  try { await api(`/api/programs/${draft.id}`, undefined, "DELETE"); location.hash = "programmes"; refresh(); } catch (e) { change({ error: e.message }); }
}
async function launch(s) {
  try { await api("/api/scene", { id: s.id }); reply(`${s.name} : lancé.`); alertUser(""); } catch (e) { alertUser(e.message); }
  refresh();
}

// ---------- Écran 3 : la météo ----------
const CLOUD = "M7 19h10a4 4 0 0 0 .4-8 5.6 5.6 0 0 0-10.7 1.300A3.4 3.4 0 0 0 7 19z", HIGH = "M7 15h10a4 4 0 0 0 .4-8 5.6 5.6 0 0 0-10.7 1.300A3.4 3.4 0 0 0 7 15z";
const SKY = {
  sun: "M12 7.500a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9zM12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.4 1.400M17.6 17.600L19 19M19 5l-1.4 1.400M6.4 17.600L5 19",
  moon: "M20 14a8 8 0 1 1-10-10 6.5 6.5 0 0 0 10 10z",
  part: `${CLOUD}M5.5 10.500a3.8 3.8 0 0 1 6-4.500M8 2v1.500M2.5 8H4M4 4l1 1`, cloud: CLOUD,
  fog: `${HIGH}M4 18.500h16M7 22h10`, rain: `${HIGH}M8 18l-1 3M12.5 18l-1 3M17 18l-1 3`,
  snow: `${HIGH}M8 19v.1M12 21v.1M16 19v.1M10 18v.1M14 18v.1`, storm: `${HIGH}M13 16l-3 3.500h3.500L11 23`,
};
// Codes météo de l'OMM
function skyIcon(shape) {
  const node = icon(SKY[shape]);
  node.classList.add(shape);
  return node;
}
function sky(code, day = 1) {
  const has = (...list) => list.includes(code);
  if (code === null || code === undefined) return ["cloud", "Inconnu"];
  if (code === 0) return [day ? "sun" : "moon", day ? "Ensoleillé" : "Ciel dégagé"];
  if (code === 1) return [day ? "part" : "moon", "Peu nuageux"];
  if (code === 2) return [day ? "part" : "cloud", "Partiellement nuageux"];
  if (code === 3) return ["cloud", "Couvert"];
  if (has(45, 48)) return ["fog", "Brouillard"];
  if (has(51, 53, 55)) return ["rain", "Bruine"];
  if (has(56, 57, 66, 67)) return ["rain", "Pluie verglaçante"];
  if (has(61, 80)) return ["rain", code === 80 ? "Averses" : "Pluie faible"];
  if (has(63, 81)) return ["rain", code === 81 ? "Averses" : "Pluie"];
  if (has(65, 82)) return ["rain", code === 82 ? "Fortes averses" : "Forte pluie"];
  if (has(71, 73, 75, 77, 85, 86)) return ["snow", "Neige"];
  if (has(95, 96, 99)) return ["storm", "Orage"];
  return ["cloud", "Nuageux"];
}
const degrees = (v) => (v === null || v === undefined ? "–" : `${fmt(Math.round(v) || 0, 0)}°`);
const some = (v, text) => (v === null || v === undefined ? undefined : text(v));
function renderWeather() {
  const w = state.weather, f = w?.forecast, inside = probes().filter((d) => !OUTDOOR.test(`${d.name} ${d.room}`));
  paint("meteo", [state.version, w, inside.map((d) => [d.name, d.state.temperature])], () => {
    if (!state.version) return [];
    if (!w) return [el("div", { class: "panel first" }, el("h2", {}, "Météo"), el("p", {}, "Cherchez votre commune pour afficher la météo du jour et de la semaine."), placeSearch())];
    if (!f) return [el("div", { class: "panel first" }, el("h2", {}, w.place), el("p", {}, w.read_at ? "La météo n'est pas disponible pour l'instant." : "Lecture de la météo…"))];
    const now = f.now, today = f.days[0] || {}, [picture, words] = sky(now.code, now.day);
    const low = Math.min(...f.days.map((d) => d.min)), high = Math.max(...f.days.map((d) => d.max)), span = high - low || 1;
    const hour = (iso) => iso?.slice(11, 16).replace(":", " h ");
    return [el("div", { class: "weather" },
      el("section", { class: "panel" },
        el("div", { class: "now-sky" }, skyIcon(picture), el("div", {}, el("h2", {}, w.place), el("div", { class: "degrees" }, `${fmt(now.temperature)}°`), el("p", {}, words))),
        el("p", { class: "today" }, el("strong", {}, `Max ${degrees(today.max)}`), el("strong", {}, `Min ${degrees(today.min)}`), el("span", { class: "soft" }, `Ressenti ${degrees(now.feels)}`)),
        facts([...inside.map((d) => [`Intérieur, ${d.room || d.name}`, `${fmt(d.state.temperature)} °C`]), ["Risque de pluie", some(today.rain, (v) => `${v} %${today.water ? `, ${fmt(today.water)} mm` : ""}`)], ["Vent", some(now.wind, (v) => `${fmt(v, 0)} km/h`)],
          ["Humidité", some(now.humidity, (v) => `${v} %`)], ["Indice UV", some(today.uv, (v) => fmt(v, 0))],
          ["Soleil", today.sunrise && `${hour(today.sunrise)} – ${hour(today.sunset)}`]])),
      el("div", { class: "weather-side" },
        el("section", { class: "panel" }, el("h2", {}, "Prochaines 24 heures"), el("div", { class: "hours" }, ...f.hours.filter((_, i) => i % 3 === 0).slice(0, 8).map((h, i) =>
          el("div", {}, el("span", { class: "soft" }, i ? `${Number(h.at.slice(11, 13))} h` : "Maintenant"), el("span", { title: sky(h.code, h.day)[1] }, skyIcon(sky(h.code, h.day)[0])),
            el("strong", {}, degrees(h.temperature)), el("small", { class: "soft" }, some(h.rain, (v) => `${v} %`) || ""))))),
        el("section", { class: "panel" }, el("h2", {}, "Cette semaine"), ...f.days.map((d, i) => {
          const bar = el("i"), [shape, label] = sky(d.code);
          bar.style.left = `${(d.min - low) / span * 100}%`;
          bar.style.right = `${(high - d.max) / span * 100}%`;
          return el("div", { class: "week" }, el("strong", {}, i ? local(d.at).toLocaleDateString("fr-FR", { weekday: "long" }) : "Aujourd'hui"),
            skyIcon(shape), el("span", { class: "soft label" }, label), el("span", { class: "soft num" }, some(d.rain, (v) => `${v} %`) || ""),
            el("span", { class: "num" }, degrees(d.min)), el("span", { class: "range", "aria-hidden": "true" }, bar), el("strong", { class: "num" }, degrees(d.max)));
        })))),
      el("p", { class: "soft credit" }, `Données Open-Meteo, lues à ${clock(w.read_at)}. Les pourcentages sont le risque de pluie.`)];
  });
}
function placeSearch() {
  const found = el("div", {}), input = el("input", { autocomplete: "off", minlength: 2, maxlength: 80, required: true, "aria-label": "Votre commune", placeholder: "Votre commune" });
  const choose = async (x) => {
    try {
      await api("/api/place", { name: x.name, latitude: x.latitude, longitude: x.longitude });
      found.replaceChildren();
      input.value = "";
      reply(`Météo : ${x.name}.`);
      refresh();
    } catch (err) { reply(err.message); }
  };
  return el("div", {}, el("form", { class: "row search", onsubmit: async (e) => {
    e.preventDefault();
    try {
      const list = await api(`/api/places?${new URLSearchParams({ q: input.value.trim() })}`);
      found.replaceChildren(...(list.length ? list.map((x) => el("button", { type: "button", class: "found", onclick: () => choose(x) }, el("strong", {}, x.name), el("span", { class: "soft" }, x.detail)))
        : [el("p", { class: "soft" }, "Aucune commune trouvée.")]));
    } catch (err) { found.replaceChildren(el("p", { class: "error" }, err.message)); }
  } }, input, el("button", { class: "primary" }, "Chercher")), found);
}
$("place-search").append(placeSearch());

// ---------- Réglages ----------
const STATUS = { ok: "Connecté", connecting: "Connexion en cours", error: "Erreur" };
const KINDS = { cover: "Volet ou store", light: "Lumière", switch: "Prise ou interrupteur", gate: "Portail ou garage", lock: "Serrure", sensor: "Capteur", meter: "Compteur d'énergie" };
const FIELD_NAMES = { allowed: "Adresses autorisées", current: "Mot de passe actuel", code: "Autorisation Shelly", username: "Identifiant", password: "Mot de passe", host: "Adresse IP", pin: "Code PIN", token: "Jeton", server: "Serveur", auth_key: "Clé", device_ids: "Identifiants" };
const FORMS = {
  tahoma_cloud: {
    help: "Les identifiants de l'application TaHoma. Ils sont enregistrés chiffrés.",
    fields: [["username", "Adresse e-mail Somfy", "email", true], ["password", "Mot de passe", "password", true]],
  },
  tahoma_local: {
    help: "Plus rapide, et votre mot de passe Somfy n'est pas nécessaire. Dans l'application TaHoma, ouvrez les paramètres de la box, touchez 7 fois son code PIN pour activer le mode développeur, puis créez un jeton.",
    fields: [["host", "Adresse IP de la box", "text", true, "Exemple : 192.168.1.20"], ["pin", "Code PIN de la box", "text", true, "Format : 1234-5678-9012"], ["token", "Jeton", "password", true]],
  },
  shelly_account: {
    help: "Vous allez saisir votre e-mail et votre mot de passe sur la page officielle de Shelly, puis revenir ici automatiquement. L'application ne voit pas votre mot de passe.",
    submit: "Continuer vers Shelly",
    fields: [],
  },
  shelly_cloud: {
    help: "Aucun mot de passe à saisir. Sur control.shelly.cloud ou dans l'application Shelly : Paramètres utilisateur, puis « Authorization cloud key ». La clé et le serveur sont sur la même page.",
    fields: [["server", "Serveur", "text", true, "Exemple : shelly-12-eu.shelly.cloud"], ["auth_key", "Clé d'autorisation", "password", true], ["device_ids", "Identifiants d'appareils (facultatif)", "text", false, "À remplir seulement si la liste n'est pas trouvée automatiquement"]],
  },
  shelly_local: {
    help: "Un ajout par boîtier. Donnez-lui une adresse IP fixe dans votre box internet.",
    fields: [["host", "Adresse IP du Shelly", "text", true, "Exemple : 192.168.1.30"], ["username", "Identifiant (facultatif)", "text", false, "Seulement pour un Shelly Gen1 protégé"], ["password", "Mot de passe (facultatif)", "password", false]],
  },
};
function renderForm() {
  const form = FORMS[$("account-type").value];
  $("account-help").textContent = form.help;
  $("account-submit").textContent = form.submit || "Se connecter";
  $("account-error").hidden = true;
  $("account-fields").replaceChildren(...form.fields.map(([name, text, type, required, hint]) =>
    el("label", {}, text, hint && el("small", {}, hint), el("input", { name, type, required, autocomplete: "off" }))));
}
$("account-type").addEventListener("change", renderForm);
$("account-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if ($("account-type").value === "shelly_account") return shellyLogin();
  const button = $("account-submit");
  button.disabled = true;
  button.textContent = "Connexion en cours";
  $("account-error").hidden = true;
  try {
    await api("/api/accounts", Object.fromEntries(new FormData(e.target)));
    renderForm();
    await refresh();
    $("account").close();
    location.hash = "accueil";
  } catch (err) {
    $("account-error").textContent = err.message;
    $("account-error").hidden = false;
    if (err.choices) {
      $("account-fields").querySelector("[name=gateway]")?.closest("label").remove();
      $("account-fields").append(el("label", {}, "Maison", el("select", { name: "gateway" },
        ...err.choices.map((c) => el("option", { value: c.id }, c.name)))));
    }
  }
  button.disabled = false;
  button.textContent = "Se connecter";
});
// Connexion sur la page de Shelly, qui revient ici avec ?code=…&state=…
function shellyLogin() {
  const secret = crypto.randomUUID();
  sessionStorage.setItem("shelly-state", secret);
  const query = new URLSearchParams({ response_type: "code", client_id: "shelly-diy", redirect_uri: `${location.origin}/`, state: secret });
  location.assign(`https://my.shelly.cloud/oauth_login.html?${query}`);
}
async function shellyReturn() {
  const query = new URLSearchParams(location.search);
  if (!query.has("code") && !query.has("error")) return;
  const expected = sessionStorage.getItem("shelly-state");
  sessionStorage.removeItem("shelly-state");
  history.replaceState(null, "", "/#reglages");  // retire le code de l'adresse
  if (query.has("error")) return reply("Connexion Shelly annulée.");
  if (!expected || query.get("state") !== expected) return alertUser("Connexion Shelly refusée par sécurité : relancez-la depuis Paramètres.");
  reply("Connexion au compte Shelly…");
  try {
    await api("/api/accounts", { type: "shelly_account", code: query.get("code") });
    reply("Compte Shelly connecté.");
    location.hash = "energie";
  } catch (e) { reply("La connexion Shelly a échoué."); alertUser(e.message); }
}
const brandOf = (type) => (type.startsWith("shelly") ? "shelly" : "tahoma");
function openAccount(brand) {
  const options = [...$("account-type").options];
  for (const o of options) o.hidden = o.disabled = brandOf(o.value) !== brand || (o.value.endsWith("_local") && !me.local);
  $("account-type").value = options.find((o) => !o.disabled).value;
  $("account-title").textContent = brand === "shelly" ? "Connecter Shelly" : "Connecter TaHoma";
  renderForm();
  $("account").showModal();
}
for (const brand of ["tahoma", "shelly"]) $(`add-${brand}`).addEventListener("click", () => openAccount(brand));
$("account-cancel").addEventListener("click", () => $("account").close());
const PARTS = ["connexions", "voix", "meteo", "ecran", "veilles", "compte"];
let me = { owner: false, local: false };
let google = {};
function loadMe() {
  return api("/api/me", undefined, "GET").then((found) => {
    me = found;
    $("me").textContent = $("menu-compte").textContent = $("password-user").value = me.email;
    $("people").hidden = $("network-form").hidden = !me.owner;
    $("leave-text").textContent = me.owner
      ? "Votre maison est effacée avec vous : connexions TaHoma et Shelly, programmes, historique d'énergie, et accès des personnes invitées. C'est irréversible."
      : "Vous n'aurez plus accès à cette maison. C'est irréversible.";
    if (me.owner) {
      $("network-ip").textContent = me.ip;
      $("network-on").checked = me.network.on;
      $("network-list").value = me.network.allowed.join("\n");
      showMembers();
    }
    render();
  }, () => {});
}
function showMembers() {
  $("members").replaceChildren(...me.members.map((m) => setting(m.email, "Peut piloter la maison", el("button", {
    type: "button", "aria-label": `Retirer ${m.email}`, onclick: () => {
      if (confirm(`Retirer l'accès de ${m.email} ?`)) api(`/api/members/${m.id}`, undefined, "DELETE").then(() => { me.members = me.members.filter((x) => x !== m); showMembers(); }, (e) => alertUser(e.message));
    },
  }, "Retirer"))));
}
$("invite").addEventListener("click", async () => {
  try {
    const { token } = await api("/api/invite", {});
    $("invite-link").value = `${location.origin}/connexion#invitation=${token}`;
    $("invite-box").hidden = false;
    $("invite-state").textContent = "Lien prêt. Envoyez-le uniquement à la personne concernée.";
  } catch (e) { $("invite-state").textContent = e.message; }
});
$("invite-copy").addEventListener("click", () => {
  $("invite-link").select();
  navigator.clipboard.writeText($("invite-link").value).then(() => { $("invite-state").textContent = "Lien copié."; },
    () => { $("invite-state").textContent = "Copie refusée par le navigateur : le lien est sélectionné, copiez-le à la main."; });
});
$("leave-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!confirm("Supprimer définitivement ce compte ?")) return;
  try { await api("/api/leave", { current: e.target.current.value }); location.replace("/connexion"); } catch (err) { $("leave-state").textContent = err.message; }
});
const addresses = () => $("network-list").value.split(/[\s,;]+/).filter(Boolean);
$("network-add").addEventListener("click", () => {
  $("network-list").value = [...new Set([...addresses(), $("network-ip").textContent])].join("\n");
});
// Envoie un formulaire et affiche le résultat juste au-dessus de son bouton.
function submitTo(name, path, body, done) {
  $(`${name}-form`).addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.target, button = form.querySelector("button.primary"), say = $(`${name}-state`);
    say.textContent = "";
    button.disabled = true;
    try { await api(path, body(form)); say.textContent = done(form); } catch (err) { say.textContent = err.message; }
    button.disabled = false;
  });
}
submitTo("password", "/api/password", (form) => {
  if (form.password.value !== form.again.value) throw new Error("Les deux nouveaux mots de passe sont différents.");
  return { current: form.current.value, password: form.password.value };
}, (form) => { form.reset(); $("password-user").value = $("me").textContent; return "Mot de passe changé."; });
submitTo("network", "/api/network", () => ({ on: $("network-on").checked, allowed: addresses() }),
  () => ($("network-on").checked ? "Enregistré. Les nouveaux appareils devront se connecter depuis ces adresses." : "Enregistré. Connexion possible depuis partout, avec le mot de passe."));
const logout = (query = "") => api(`/api/logout${query}`, {}).then(() => location.replace("/connexion"), (e) => alertUser(e.message));
$("logout").addEventListener("click", () => logout());
$("logout-all").addEventListener("click", () => { if (confirm("Déconnecter tous vos appareils, y compris celui-ci ? Si le réseau est limité, il faudra vous reconnecter depuis une adresse autorisée.")) logout("?everywhere=true"); });
let part = "connexions";
function setText(id, text) { if ($(id).textContent !== text) $(id).textContent = text; }
function openPart(id) {
  part = PARTS.includes(id) ? id : "connexions";
  for (const box of document.querySelectorAll("[data-part]")) box.hidden = box.dataset.part !== part;
  for (const a of document.querySelectorAll(".menu a")) if (a.hash.endsWith(`/${part}`)) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
}
function renderSettings() {
  const failing = state.accounts.filter((a) => a.status === "error").length, w = state.weather;
  setText("menu-connexions", failing ? "À vérifier" : plural(state.accounts.length, "compte", "comptes"));
  setText("menu-voix", $("ear").checked ? `« ${$("keyword").value} »` : "Écoute désactivée");
  setText("menu-meteo", w?.place || "Commune à choisir");
  renderSleepSettings();
  setText("menu-ecran", dark() ? "Sombre" : "Clair");
  for (const b of $("theme").children) b.setAttribute("aria-pressed", String((b.value === "dark") === dark()));
  for (const brand of ["tahoma", "shelly"]) {
    const list = state.accounts.filter((a) => brandOf(a.type) === brand);
    setText(`add-${brand}`, list.length ? "Ajouter un compte" : "Connecter");
    $(`add-${brand}`).hidden = !me.owner;
    $(`add-${brand}`).classList.toggle("primary", !list.length);
    paint(`accounts-${brand}`, [me.owner, list], () => list.map(accountLine));
  }
  paint("place", [w?.place, w?.temperature], () => (w ? [setting(w.place, w.temperature === null ? "Lecture en cours" : `${fmt(w.temperature)} °C en ce moment`,
    el("button", { type: "button", "aria-label": "Retirer la commune", onclick: () => api("/api/place", undefined, "DELETE").then(refresh, (e) => alertUser(e.message)) }, "Retirer"))] : []));
  paint("indoor", [probes().map((d) => [d.name, d.room, d.state.temperature])], () => (probes().length
    ? probes().map((d) => setting(d.name, d.room || "Sans pièce", el("strong", { class: "value" }, `${fmt(d.state.temperature)} °C`)))
    : [el("p", { class: "soft" }, "Aucune sonde trouvée. Elle s'affichera ici dès qu'une sonde sera ajoutée à TaHoma ou à Shelly.")]));
}
function setting(title, text, control) {
  return el("div", { class: "setting" }, el("span", {}, el("strong", {}, title), text && el("small", {}, text)), control);
}
function accountLine(a) {
  return el("div", { class: "setting" },
    el("span", {}, el("strong", {}, el("span", { class: `dot ${a.status}` }), a.status === "ok" ? `Connecté, ${plural(a.devices, "appareil", "appareils")}` : STATUS[a.status]),
      el("small", {}, [a.label, a.detail].filter(Boolean).join(" · ")), a.error && el("small", { class: "error" }, a.error)),
    me.owner && el("div", { class: "row" },
      a.status === "error" && el("button", { type: "button", class: "primary", onclick: () => api(`/api/accounts/${a.id}/reconnect`, {}).then(refresh, (e) => alertUser(e.message)) }, "Reconnecter"),
      el("button", {
        type: "button", "aria-label": `Retirer ${a.label}`, onclick: () => {
          if (confirm(`Retirer ${a.label} ? Ses identifiants, vos réglages d'appareils et son relevé d'énergie seront effacés.`))
            api(`/api/accounts/${a.id}`, undefined, "DELETE").then(refresh, (e) => alertUser(e.message));
        },
      }, "Retirer")));
}
$("examples").append(...["Ferme tous les volets", "Mets le volet du salon à 50 %", "Éteins tout", "Quelle est la consommation ?"].map((text) =>
  el("button", { type: "button", onclick: () => { $("voice-text").value = text.replace(" ?", ""); $("voice-text").focus(); } }, text)));
function renderDevices() {
  const list = state.devices.map(({ state: s, measured, ...d }) => ({ ...d, motion: undefined, text: describe({ ...d, state: s }) }));
  paint("device-settings", list, () => (list.length ? list.map((d) => el("div", { class: "line" },
    el("div", {}, el("strong", {}, d.name), el("small", {}, [d.room || "Sans pièce", KINDS[d.kind], d.text, d.hidden && "masqué"].filter(Boolean).join(" · "))),
    el("button", { type: "button", "data-key": `edit/${d.id}`, "aria-label": `Modifier ${d.name}`, onclick: () => edit(d) }, "Modifier"))) : [el("p", { class: "soft" }, "Aucun appareil pour l'instant.")]));
}
function edit(d) {
  // Un relais peut commander une lampe ou un portail ; les autres types sont fixés par l'appareil.
  const kinds = d.native_kind === "switch" || d.native_kind === "light" ? ["light", "switch", "gate"] : [d.native_kind];
  const rooms = [...new Set(state.devices.map((x) => x.room).filter(Boolean))];
  $("edit-form").replaceChildren(
    el("h2", { id: "edit-title" }, "Modifier l'appareil"),
    el("label", {}, "Nom", el("input", { name: "name", value: d.name, required: true, maxlength: 80 })),
    el("label", {}, "Pièce", el("input", { name: "room", value: d.room, list: "rooms", maxlength: 80 })),
    el("datalist", { id: "rooms" }, ...rooms.map((r) => el("option", { value: r }))),
    el("label", {}, "Type", el("select", { name: "kind" }, ...kinds.map((k) => el("option", { value: k, selected: k === d.kind }, KINDS[k])))),
    el("label", { class: "check" }, el("input", { type: "checkbox", name: "hidden", checked: d.hidden }), "Masquer cet appareil"),
    el("div", { class: "row end" }, el("button", { value: "cancel", formnovalidate: true }, "Annuler"),
      el("button", { class: "primary", value: "save" }, "Enregistrer")));
  $("edit-form").onkeydown = (e) => {
    if (e.key === "Enter" && e.target.tagName === "INPUT") { e.preventDefault(); $("edit-form").querySelector("[value=save]").click(); }
  };
  $("edit").returnValue = "";
  $("edit").onclose = async () => {
    if ($("edit").returnValue !== "save") return;
    const f = new FormData($("edit-form"));
    try {
      await api("/api/override", { device: d.id, name: f.get("name"), room: f.get("room"), kind: f.get("kind"), hidden: f.has("hidden") });
      refresh();
    } catch (e) { alertUser(e.message); }
  };
  $("edit").showModal();
}

// ---------- Voix ----------
const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
let recognition = null;
let pending = null;

let hideReply = 0;
function reply(text, ...extra) {
  $("voice-reply").replaceChildren(el("span", {}, text), ...extra);
  clearTimeout(hideReply);
  if (!pending) hideReply = setTimeout(() => $("voice-reply").replaceChildren(), extra.length ? 12000 : 5000);
}
let speaking = 0;
function speak(text, then) {
  if (!$("speak").checked || !window.speechSynthesis) return then?.();
  speechSynthesis.cancel();
  const turn = ++speaking;
  // Pendant ce temps, l'écoute ignore le micro : l'application s'écouterait parler.
  const done = () => { if (speaking !== turn) return; speaking = 0; clearTimeout(guard); ear?.node?.port.postMessage("reset"); then?.(); };
  const guard = setTimeout(done, 2000 + text.length * 90);  // certains navigateurs ne signalent pas la fin
  const u = new SpeechSynthesisUtterance(text);
  u.lang = "fr-FR";
  u.onend = u.onerror = done;
  speechSynthesis.speak(u);
}

// ---------- Écoute permanente ----------
// Le micro est découpé ici (micro.js) ; le serveur nettoie le son et y cherche le mot-clé (ear.py).
let ear = null;
let earWait = 0;
let awakeUntil = 0;
let chunks = [];     // morceaux de voix pas encore envoyés
let sending = false;
let turn = 0;        // prise de parole en cours
let noticed = 0;     // la dernière où le mot-clé a été signalé
const earId = [...crypto.getRandomValues(new Uint8Array(8))].map((n) => n.toString(16).padStart(2, "0")).join("");
function earText(text) { $("ear-state").textContent = text; }
function earReady() {
  if (!ear?.ctx) return;
  const asleep = ear.ctx.state !== "running";
  $("mic").classList.toggle("ear", !asleep);
  earText(asleep ? "Touchez l'écran une fois pour activer le micro." : `En écoute. Dites « ${$("keyword").value} », puis votre commande.`);
  if (asleep) reply("Touchez l'écran une fois pour activer l'écoute.");
}
async function startEar() {
  clearTimeout(earWait);
  $("ear-test").hidden = !$("ear").checked;
  if (!$("ear").checked) { $("mic").classList.remove("ear"); return earText(""); }
  if (ear || recognition || document.hidden || stage === "photos") return;
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) return earText("Ce navigateur ne permet pas l'écoute permanente.");
  const mine = ear = {};
  try {
    api(`/api/keyword?${new URLSearchParams({ word: $("keyword").value })}`, undefined, "GET").catch(() => {});  // charge le modèle d'avance
    // Sans les traitements du navigateur : prévus pour les appels, ils effacent les voix éloignées.
    mine.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 } });
    if (ear !== mine) return closeEar(mine);
    mine.ctx = new AudioContext({ sampleRate: 16000 });
    await mine.ctx.audioWorklet.addModule("/micro.js");
    if (ear !== mine) return closeEar(mine);
    mine.node = new AudioWorkletNode(mine.ctx, "micro");
    mine.node.port.onmessage = ({ data }) => { if (ear !== mine) return; if (data.sound) heard(data); else showLevel(data); };
    mine.ctx.createMediaStreamSource(mine.stream).connect(mine.node).connect(mine.ctx.destination);
    mine.stream.getAudioTracks()[0].onended = () => { if (ear === mine) { stopEar(); earWait = setTimeout(startEar, 2000); } };
    mine.ctx.onstatechange = earReady;
    setTimeout(() => { if (ear === mine) earReady(); }, 500);
  } catch (e) {
    closeEar(mine);
    if (ear !== mine) return;
    ear = null;
    $("mic").classList.remove("ear");
    const message = { NotAllowedError: MIC_ERRORS["not-allowed"], NotFoundError: MIC_ERRORS["audio-capture"] }[e.name];
    earText(message || "Le micro est déjà utilisé ou indisponible. Nouvel essai dans quelques secondes.");
    if (message) reply(message); else earWait = setTimeout(startEar, 10000);
  }
}
function closeEar(old) {
  old.stream?.getTracks().forEach((t) => { t.onended = null; t.stop(); });
  if (old.ctx) { old.ctx.onstatechange = null; old.ctx.close().catch(() => {}); }
}
function stopEar(then) {
  clearTimeout(earWait);
  const old = ear;
  ear = null;
  if (old) closeEar(old);
  then?.();
}
addEventListener("pointerdown", () => { if (ear?.ctx?.state === "suspended") ear.ctx.resume(); });
function showLevel({ level, speech }) {
  if (view !== "reglages") return;
  $("ear-level").style.width = `${Math.min(100, level * 4)}%`;
  $("ear-level").classList.toggle("on", speech);
}
function chime(...notes) {
  if (!ear?.ctx) return;
  notes.forEach((hz, i) => {
    const note = ear.ctx.createOscillator(), volume = ear.ctx.createGain(), t = ear.ctx.currentTime + i * .09;
    note.frequency.value = hz;
    volume.gain.setValueAtTime(.12, t);
    volume.gain.exponentialRampToValueAtTime(.001, t + .12);
    note.connect(volume).connect(ear.ctx.destination);
    note.start(t);
    note.stop(t + .13);
  });
}
function wakeUp(seconds) {
  awakeUntil = Date.now() + seconds * 1000;
  stayAwake();
  // Le bip attend un instant : si l'ordre suit tout de suite, il ne le couvre pas.
  const before = turn;
  setTimeout(() => { if (turn === before) chime(660, 880); }, 350);
}
function stayAwake() {
  lastActivity = Date.now();
  if ($("veille").open) $("veille").close();
}
function heard(chunk) {
  if (speaking || recognition) { chunks = []; turn++; ear?.node?.port.postMessage("reset"); return; }
  if (chunk.start) turn++;
  chunks.push({ ...chunk, turn });
  if (!sending) drain();
}
async function drain() {
  sending = true;
  let awake = false;
  while (chunks.length) {
    // Si le serveur a pris du retard, les morceaux d'une même phrase partent ensemble.
    const now = chunks[0].turn, group = [];
    while (chunks.length && chunks[0].turn === now) group.push(chunks.shift());
    const { start } = group[0], { end } = group.at(-1);
    if (start) awake = Date.now() - 1500 < awakeUntil;
    try {
      const r = await fetch(`/api/listen?${new URLSearchParams({ keyword: $("keyword").value, id: earId, start, end, awake })}`, {
        method: "POST", headers: { "Content-Type": "application/octet-stream", "X-Domotique": "1" }, body: new Blob(group.map((c) => c.sound)),
      });
      if (r.status === 401) return location.replace("/connexion");
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "L'écoute ne répond pas.");
      const { done, wake, text } = await r.json();
      if (speaking || recognition) continue;
      if (!done) {
        if (wake && noticed !== now) { noticed = now; stayAwake(); $("mic").classList.add("hearing"); reply("Je vous écoute…"); }
        continue;
      }
      if (!end) {  // la suite de cette phrase ne sert plus
        chunks = chunks.filter((c) => c.turn !== now);
        if (turn === now) { turn++; ear?.node?.port.postMessage("reset"); }
      }
      understood(wake, text);
    } catch (e) {
      $("ear-heard").textContent = e instanceof TypeError ? "L'application ne répond pas." : e.message;
      chunks = chunks.filter((c) => c.turn !== now);
      if (turn === now) ear?.node?.port.postMessage("reset");
      $("mic").classList.remove("hearing");
    }
  }
  sending = false;
}
function understood(wake, text) {
  $("mic").classList.remove("hearing");
  $("ear-heard").textContent = text ? `Compris : « ${text} »` : wake ? "Mot-clé reconnu, sans commande claire." : "Voix captée, sans mot-clé.";
  if (!text) { if (wake) { reply("Oui ? Je vous écoute."); wakeUp(8); } return; }
  awakeUntil = 0;
  stayAwake();
  chime(880);  // l'ordre est reconnu : on le signale avant que la box ait répondu
  reply(`« ${text} »`);
  send(text, { spoken: true });
}
$("keyword").value = localStorage.getItem("keyword") || "Ok Maison";
$("keyword").addEventListener("change", async () => {
  const word = $("keyword").value.trim().replace(/\s+/g, " "), old = localStorage.getItem("keyword") || "Ok Maison";
  $("keyword").value = old;
  if (word.replace(/[^\p{L}]/gu, "").length < 5) return reply("Choisissez un mot-clé d'au moins 5 lettres, sinon il se déclencherait tout seul.");
  try {
    const { unknown } = await api(`/api/keyword?${new URLSearchParams({ word })}`, undefined, "GET");
    if (unknown.length) return reply(`Le micro ne connaît pas « ${unknown.join(" ")} ». Choisissez des mots français courants.`);
  } catch (e) { return reply(e.message); }
  $("keyword").value = word;
  localStorage.setItem("keyword", word);
  reply(`Mot-clé enregistré : « ${word} ».`);
  earReady();
});
$("ear").checked = localStorage.getItem("ear") === "yes";
$("ear").addEventListener("change", () => {
  localStorage.setItem("ear", $("ear").checked ? "yes" : "no");
  if ($("ear").checked) startEar(); else stopEar(startEar);
});
let context = "";
async function send(heard, { confirmed = false, spoken = false } = {}) {
  const texts = (Array.isArray(heard) ? heard : [heard]).map((t) => t.trim()).filter(Boolean).slice(0, 5);
  const text = texts[0];
  if (!text) return;
  if (pending && !confirmed) {
    const waiting = pending;
    pending = null;
    if (/^(oui|ouais|ok|d'accord|vas-y|confirme|je confirme)(?![a-zà-ÿ])/i.test(text)) return send(waiting, { confirmed: true, spoken });
    if (/^(non|annule)/i.test(text)) return reply("Annulé.");
  }
  try {
    const r = await api("/api/voice", { texts, context, confirmed });
    const quote = el("small", {}, `« ${text} »`);
    if (r.confirm) {
      pending = context ? [`${context} ${text}`] : texts;
      reply(r.reply, quote,
        el("button", { type: "button", class: "primary", onclick: () => { const p = pending; pending = null; if (p) send(p, { confirmed: true }); } }, "Oui"),
        el("button", { type: "button", onclick: () => { pending = null; reply("Annulé."); } }, "Non"));
    } else reply(r.reply, quote);
    context = r.question ? (r.reply.startsWith("Que dois-je") || !context ? text : `${context} ${text}`).slice(0, 200) : r.confirm ? context : "";
    // Après une question posée à voix haute, le micro se rouvre tout seul.
    speak(r.reply, spoken && (r.confirm || r.question) ? () => { if (ear) wakeUp(10); else if (!recognition) listen(); } : undefined);
  } catch (e) { reply(e.message); speak(e.message); }
  setTimeout(refresh, 300);
}
const MIC_ERRORS = {
  "not-allowed": "Le micro est bloqué. Autorisez-le dans la barre d'adresse du navigateur.",
  "service-not-allowed": "Ce navigateur bloque la reconnaissance vocale. Utilisez Chrome ou Edge.",
  "audio-capture": "Aucun micro détecté.",
  "network": "La reconnaissance vocale a besoin d'internet.",
  "no-speech": "Je n'ai rien entendu.",
};
function listen() {
  if (recognition) return recognition.stop();
  if (ear?.ctx?.state === "running") { reply("Je vous écoute."); return wakeUp(10); }
  if (!Recognition) return reply("Ce navigateur ne gère pas la voix. Utilisez Chrome ou Edge, ou écrivez la commande dans Paramètres.");
  window.speechSynthesis?.cancel();
  speaking = 0;
  recognition = new Recognition();
  recognition.lang = "fr-FR";
  recognition.interimResults = true;
  recognition.maxAlternatives = 5;
  let sent = false, partial = "", failed = false;
  recognition.onresult = (e) => {
    const last = e.results[e.results.length - 1];
    partial = last[0].transcript;
    reply(partial);
    if (last.isFinal && !sent) {
      sent = true;
      send([...last].map((a) => a.transcript), { spoken: true });
    }
  };
  recognition.onerror = (e) => {
    if (e.error === "aborted") return;
    failed = true;
    reply(MIC_ERRORS[e.error] || "La reconnaissance vocale a échoué.");
  };
  recognition.onend = () => {
    recognition = null;
    earWait = setTimeout(startEar, 400);
    $("mic").setAttribute("aria-pressed", "false");
    lastActivity = Date.now();
    if (sent) return;
    // Micro arrêté avant la transcription finale : on garde ce qui a été entendu.
    if (partial) send(partial, { spoken: true });
    else if (!failed) reply("Je n'ai rien entendu. Parlez juste après avoir touché le micro.");
  };
  $("mic").setAttribute("aria-pressed", "true");
  if (!pending && !context) reply("Je vous écoute.");
  stopEar(() => { try { recognition?.start(); } catch { recognition?.onend(); } });
}
$("mic").addEventListener("click", listen);
$("voice-form").addEventListener("submit", (e) => {
  e.preventDefault();
  send($("voice-text").value);
  $("voice-text").value = "";
});
$("speak").checked = localStorage.getItem("speak") !== "no";
$("speak").addEventListener("change", (e) => localStorage.setItem("speak", e.target.checked ? "yes" : "no"));

// ---------- Veille ----------
// Après 5 minutes sans toucher l'écran, sans commande vocale ni appareil qui change : écran noir et cadrans.
let lastActivity = Date.now();
let lastStates = "";
for (const type of ["pointerdown", "pointermove", "keydown", "wheel", "touchstart"]) addEventListener(type, () => { lastActivity = Date.now(); }, { passive: true, capture: true });
function noteChanges() {
  const now = JSON.stringify(state.devices.filter((d) => !ofShelly(d) && d.kind !== "sensor").map((d) => [d.id, d.state]));
  if (now !== lastStates) lastActivity = Date.now();
  lastStates = now;
}
// Réglages propres à cet écran.
const pick = (key, choices, usual) => { const v = localStorage.getItem(key); return v in choices ? v : usual; };
const DELAYS = { 1: "1 minute", 2: "2 minutes", 5: "5 minutes", 10: "10 minutes", 15: "15 minutes", 30: "30 minutes", 60: "1 heure" };
const THEMES = { tableau: "Tableau", plein: "Plein écran", flou: "Fond flou" };
const FRAMES = { chene: "Chêne", noyer: "Noyer", noir: "Noir", aucun: "Aucun" };
const SPACES = { fin: "Fin", moyen: "Moyen", large: "Large" };  // zone blanche autour des photos et entre elles
const LIGHTS = Object.fromEntries([10, 20, 30, 40, 50, 60, 70, 80, 90, 100].map((n) => [n, `${n} %`]));
const EVERY = { 30: "30 s", 60: "1 min", 300: "5 min" };  // 30 s au moins, pour laisser le temps au préchargement
const EFFECTS = { fondu: "Fondu", glisse: "Glissement", flou: "Flou" };
const saver = () => ({
  dials: localStorage.getItem("sleep-dials") !== "no", photos: localStorage.getItem("sleep-photos") === "yes",
  after: Number(pick("sleep-after", DELAYS, "5")), next: Number(pick("photos-after", DELAYS, "5")),
  theme: pick("show-theme", THEMES, "tableau"), frame: pick("show-frame", FRAMES, "chene"), space: pick("show-space", SPACES, "moyen"),
  light: Number(pick("show-light", LIGHTS, "40")),
  every: Number(pick("show-every", EVERY, "30")), effect: pick("show-effect", EFFECTS, "fondu"),
});
let sleptAt = 0;
let stage = "";  // "dials" ou "photos"
function sleep(wanted) {
  if ($("veille").open) return;
  const s = saver();
  sleptAt = Date.now();
  setStage(wanted || (s.dials ? "dials" : "photos"));
  $("veille").showModal();
  if (s.photos || stage === "photos") show.prepare();
  renderSleep();
}
function setStage(next) {
  stage = next;
  sessionStorage.setItem("veille", stage);  // une mise à jour de l'application ne réveille pas l'écran
  $("veille-dials").hidden = stage !== "dials";
  $("veille-photos").hidden = stage !== "photos";
  $("veille-note").hidden = true;
  renderTempoAlert();
  if (stage === "photos") {  // micro coupé ; il revient au réveil
    stopEar();
    chunks = [];
    $("mic").classList.remove("ear", "hearing");
    $("veille-photos").style.setProperty("--veil", 1 - saver().light / 100);
    show.start();
  } else show.stop();
}
function renderSleep() {
  if (!$("veille").open) return;
  if (stage === "dials") {
    const s = saver();
    if (s.photos && show.ready() && Date.now() - sleptAt >= s.next * 60000) return setStage("photos");
    drawDials("veille-dials", gauges(), false);
  }
  // Léger déplacement chaque minute, pour ne pas marquer l'écran.
  const minute = Math.floor(Date.now() / 60000);
  for (const id of ["veille-dials", "veille-note", "veille-tempo"]) $(id).style.translate = `${[0, 14, 0, -14][minute % 4]}px ${[-10, 0, 10, 0][minute % 4]}px`;
}
$("veille").addEventListener("click", () => $("veille").close());
$("veille").addEventListener("keydown", (e) => { e.preventDefault(); $("veille").close(); });
$("veille").addEventListener("pointermove", (e) => { if (e.pointerType === "mouse" && Math.abs(e.movementX) + Math.abs(e.movementY) > 4) $("veille").close(); });
$("veille").addEventListener("close", () => { sessionStorage.removeItem("veille"); stage = ""; show.stop(); show.empty(); lastActivity = Date.now(); render(); refresh(); startEar(); });
$("sleep-now").addEventListener("click", () => sleep("dials"));
$("photos-now").addEventListener("click", () => sleep("photos"));
setInterval(() => {
  if (stage) return;
  const s = saver();
  if ((s.dials || s.photos) && !document.hidden && !recognition && !pending && !document.querySelector("dialog[open]") && Date.now() - lastActivity >= s.after * 60000) sleep();
}, 1000);

// ---------- Diaporama ----------
// Les photos passent par lots de dix : pendant qu'un lot défile, le suivant se charge en mémoire et l'ancien
// est oublié. Rien n'est écrit sur la tablette.
const BATCH = 10;
const ratioOf = (img) => img.ratio || img.naturalWidth / img.naturalHeight || 1.5;
const upright = (img) => ratioOf(img) < 1;
// Combien de photos verticales tiennent côte à côte : on accepte d'en rogner un peu les bords, pas plus.
function roomFor(imgs, { theme, space }) {
  const edge = theme === "plein" ? 0 : Math.min(innerWidth, innerHeight) * { fin: .03, moyen: .08, large: .18 }[space], width = innerWidth - edge;
  const height = theme === "plein" ? innerHeight : Math.min(innerHeight - edge, width * .7);
  let total = 0, count = 0;
  for (const img of imgs) { total += ratioOf(img); if (count && total > width / height * 1.2) break; count++; }
  return count;
}
const show = (() => {
  let known = [], readAt = 0, order = [], at = -1, timer = 0, problem = "", preparing = null, run = 0, waited = 0;
  const loaded = new Map();  // rang -> image prête, ou null si elle est illisible
  const asked = new Set();
  const size = () => Math.min(2560, Math.max(800, Math.ceil(Math.max(innerWidth, innerHeight) * Math.min(devicePixelRatio || 1, 2) / 320) * 320));
  async function readList() {
    if (known.length && Date.now() - readAt < 3600000) return;
    const { photos } = await api("/api/photos", undefined, "GET");
    [known, readAt] = [photos, Date.now()];
    problem = known.length ? "" : "Aucune photo dans le dossier choisi.";
  }
  function extend(until) {  // un nouveau tour mélangé quand toutes sont passées
    while (known.length && order.length <= until) {
      const turn = [...known];
      for (let i = turn.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [turn[i], turn[j]] = [turn[j], turn[i]]; }
      if (turn.length > 1 && turn[0] === order.at(-1)) turn.push(turn.shift());
      order.push(...turn);
    }
  }
  function load(rank, mine) {
    return new Promise((done) => {
      const img = new Image();
      const end = (ok) => { if (mine === run) loaded.set(rank, ok ? img : null); done(); };
      img.onload = () => end(true);
      img.onerror = () => end(false);
      img.alt = "";
      img.src = `/api/photos/${encodeURIComponent(order[rank])}?size=${size()}`;
    });
  }
  async function loadBatch(batch) {
    if (asked.has(batch)) return;
    asked.add(batch);
    const mine = run;
    try { await readList(); } catch (e) { if (!known.length) { problem = e.message; asked.delete(batch); return; } }
    if (mine !== run) return;
    extend((batch + 1) * BATCH);
    if (!order.length) return asked.delete(batch);
    for (let i = batch * BATCH; i < (batch + 1) * BATCH; i += 2) {
      if (mine !== run) return;
      await Promise.all([load(i, mine), load(i + 1, mine)]);
    }
  }
  const firstReady = (from) => { for (let i = from; i < from + BATCH * 2; i++) if (loaded.get(i)) return i; return -1; };
  async function step() {
    clearTimeout(timer);
    if (stage !== "photos") return;
    const s = saver(), mine = run, next = firstReady(at + 1);
    if (next < 0) {
      // Pas encore prête : l'image actuelle reste en place. Un lot entièrement en échec est redemandé.
      const batch = Math.floor(Math.max(0, at + 1) / BATCH), ranks = Array.from({ length: BATCH }, (_, i) => batch * BATCH + i);
      if (ranks.every((r) => r <= at || loaded.has(r))) { at = batch * BATCH + BATCH - 1; if (!problem) problem = "Les photos ne se chargent pas."; }
      loadBatch(Math.floor((at + 1) / BATCH));
      if (!$("veille-photos").firstChild) { $("veille-note").textContent = problem || "Chargement des photos…"; $("veille-note").hidden = false; }
      timer = setTimeout(step, problem ? 15000 : 1000);
      return;
    }
    // Une photo verticale emmène avec elle les prochaines verticales déjà chargées.
    let ranks = [next];
    if (upright(loaded.get(next))) {
      const seen = new Set([order[next]]);
      for (let i = next + 1; i < next + BATCH * 2; i++)
        if (loaded.get(i) && upright(loaded.get(i)) && !seen.has(order[i])) { seen.add(order[i]); ranks.push(i); }
      const wanted = roomFor(ranks.map((r) => loaded.get(r)), s), last = Math.floor(next / BATCH) * BATCH + BATCH;
      let loading = false;
      for (let i = next; i < last; i++) loading ||= !loaded.has(i);
      if (wanted === ranks.length && loading && ++waited < 10) { timer = setTimeout(step, 1000); return; }  // d'autres arrivent
      ranks = ranks.slice(0, wanted);
    }
    waited = 0;
    const imgs = ranks.map((r) => loaded.get(r));
    await Promise.all(imgs.map((img) => img.decode().catch(() => {})));  // affichées quand même
    if (mine !== run || stage !== "photos") return;
    at = next;
    for (const r of ranks.slice(1)) loaded.set(r, null);  // déjà montrées
    problem = "";
    $("veille-note").hidden = true;
    present($("veille-photos"), imgs, s);
    const batch = Math.floor(at / BATCH);
    loadBatch(batch).then(() => loadBatch(batch + 1));
    for (const rank of loaded.keys()) if (rank < at - 1) loaded.delete(rank);
    timer = setTimeout(step, Math.max(30, s.every) * 1000);
  }
  return {
    prepare() { loadBatch(Math.floor(Math.max(0, at + 1) / BATCH)); },
    ready: () => firstReady(at + 1) >= 0,
    start() { step(); },
    stop() { clearTimeout(timer); $("veille-photos").replaceChildren(); },
    empty() { run++; loaded.clear(); asked.clear(); at = -1; order = []; },
    forget() { this.empty(); known = []; readAt = 0; problem = ""; },
    sample: () => known,
  };
})();
// Pose une page (une photo, ou plusieurs verticales) selon le thème et fait sortir la précédente avec l'effet choisi.
function present(box, imgs, s) {
  const old = [...box.children], img = imgs[0], src = img.currentSrc || img.src;
  const row = el("div", { class: "row-photos" }, ...imgs.map((i) => {
    const cell = el("div", { class: "cell" }, i);
    cell.style.flexGrow = ratioOf(i) * 100;  // sous 1, la ligne ne serait pas remplie
    return cell;
  }));
  let slide;
  if (s.theme === "tableau") slide = el("div", { class: "slide wall" }, el("div", { class: `frame ${s.frame}` }, el("div", { class: "mat" }, row)));
  else if (s.theme === "flou") {
    const back = el("canvas", { class: "haze", width: 48, height: 30 });
    try { back.getContext("2d").drawImage(img, 0, 0, 48, 30); } catch { /* fond uni */ }
    slide = el("div", { class: "slide blurry" }, back, row);
  } else slide = el("div", { class: "slide full" }, row);
  slide.dataset.src = src;
  slide.classList.add(`space-${s.space}`);
  box.className = `show ${s.effect}`;
  if (old.length) slide.classList.add("in");
  box.append(slide);
  for (const o of old) { o.classList.remove("in"); o.classList.add("out"); }
  setTimeout(() => old.forEach((o) => o.remove()), 1700);
}

// ---------- Réglages des veilles ----------
function options(select, choices, key, usual) {
  select.replaceChildren(...Object.entries(choices).map(([v, text]) => el("option", { value: v }, text)));
  select.value = pick(key, choices, usual);
  select.addEventListener("change", () => { localStorage.setItem(key, select.value); render(); });
}
options($("sleep-after"), DELAYS, "sleep-after", "5");
options($("photos-after"), DELAYS, "photos-after", "5");
options($("show-light"), LIGHTS, "show-light", "40");
for (const id of ["sleep-dials", "sleep-photos"]) {
  $(id).checked = saver()[id.slice(6)];
  $(id).addEventListener("change", () => { localStorage.setItem(id, $(id).checked ? "yes" : "no"); render(); });
}
function renderSleepSettings() {
  const s = saver(), folder = google.folder;
  setText("menu-veilles", !s.dials && !s.photos ? "Désactivées" : `Après ${DELAYS[s.after]}`);
  setText("photos-text", folder ? `Dossier « ${folder.name} » de Google Drive.` : "Connectez Google Drive et choisissez un dossier dans Connexions.");
  $("sleep-photos").disabled = !folder && !s.photos;
  $("photos-now").disabled = !folder;
  $("photos-delay").hidden = !s.dials || !s.photos;
  $("sleep-after").disabled = !s.dials && !s.photos;
  setText("photos-style", [THEMES[s.theme], s.theme === "tableau" && (s.frame === "aucun" ? "Sans cadre" : FRAMES[s.frame]), EVERY[s.every], EFFECTS[s.effect]].filter(Boolean).join(" · "));
}
const SETUP = { "show-theme": [THEMES, "theme"], "show-frame": [FRAMES, "frame"], "show-space": [SPACES, "space"], "show-every": [EVERY, "every"], "show-effect": [EFFECTS, "effect"] };
let previews = [];
function drawSetup() {
  const s = saver();
  for (const [id, [choices, name]] of Object.entries(SETUP))
    $(id).replaceChildren(...Object.entries(choices).map(([v, text]) => el("button", {
      type: "button", "aria-pressed": String(String(s[name]) === v), onclick: () => { localStorage.setItem(id, v); drawSetup(); render(); },
    }, text)));
  $("show-frame-line").hidden = s.theme !== "tableau";
  $("show-space-line").hidden = s.theme === "plein";
  const next = previews.length ? previews.push(previews.shift()) && previews.at(-1) : null;
  if (next) present($("setup-preview"), next.map((i) => Object.assign(i.cloneNode(), { ratio: ratioOf(i) })), s);
}
// Aperçu : deux photos du dossier, ou deux paysages dessinés s'il n'y en a pas.
function landscape(sky, hill, sun) {
  const c = el("canvas", { width: 480, height: 320 }), g = c.getContext("2d"), shade = g.createLinearGradient(0, 0, 0, 320);
  sky.forEach((color, i) => shade.addColorStop(i, color));
  g.fillStyle = shade; g.fillRect(0, 0, 480, 320);
  g.fillStyle = "#fff6d8"; g.beginPath(); g.arc(sun, 110, 26, 0, 7); g.fill();
  hill.forEach((color, i) => { g.fillStyle = color; g.beginPath(); g.ellipse(140 + i * 210, 330 + i * 12, 300, 150 - i * 30, 0, 0, 7); g.fill(); });
  const img = new Image();
  img.alt = "";
  img.src = c.toDataURL("image/jpeg", .9);
  return img;
}
$("photos-setup").addEventListener("click", async () => {
  previews = [[landscape(["#8fc3ea", "#f7e3c4"], ["#5f8f6b", "#3f6f57"], 350)], [landscape(["#3d3f74", "#ee9a6b"], ["#5a4a6e", "#352f4d"], 130)]];
  $("setup-preview").replaceChildren();
  $("setup").showModal();
  drawSetup();
  if (!google.folder) return;
  try {
    const { photos } = await api("/api/photos", undefined, "GET");
    const some = photos.slice(0, 6).map((id) => { const i = new Image(); i.alt = ""; i.src = `/api/photos/${encodeURIComponent(id)}?size=800`; return i; });
    const read = await Promise.all(some.map((i) => i.decode().then(() => i, () => null)));
    const good = read.filter(Boolean), tall = good.filter(upright), pages = good.filter((i) => !upright(i)).map((i) => [i]);
    if (tall.length) pages.splice(1, 0, tall.slice(0, roomFor(tall, saver())));
    if (pages.length) { previews = pages; drawSetup(); }
  } catch { /* les paysages dessinés suffisent */ }
});
$("setup-close").addEventListener("click", () => $("setup").close());

// ---------- Google Drive ----------
function loadGoogle() {
  return api("/api/google", undefined, "GET").then((found) => {
    if (found.folder?.id !== google.folder?.id) show.forget();
    google = found;
    renderGoogle();
    render();
  }, () => {});
}
function renderGoogle() {
  const { ready, email, folder, broken } = google, local = google.back && google.back !== location.origin;
  $("add-google").hidden = !me.owner || !ready || (Boolean(email) && !broken) || local;
  $("add-google").textContent = broken ? "Reconnecter" : "Connecter";
  $("add-google").classList.add("primary");
  $("google").replaceChildren(...[
    ready === false && el("p", { class: "soft note" }, "La clé Google n'est pas encore installée sur le serveur. La marche à suivre est dans le fichier README, partie « Photos de la veille »."),
    ready && local && me.owner && (!email || broken) && el("p", { class: "notice" }, "Google n'accepte pas l'adresse de cette page. Ouvrez ", el("a", { href: `${google.back}/#reglages/connexions` }, google.back), " sur ce PC et connectez Google depuis là. Une seule fois suffit."),
    email && setting(broken ? "À reconnecter" : "Connecté", email, me.owner && el("button", { type: "button", onclick: () => {
      if (confirm("Retirer Google Drive ? Vos photos restent dans Google, l'application n'y aura plus accès.")) api("/api/google", undefined, "DELETE").then(loadGoogle, (e) => alertUser(e.message));
    } }, "Retirer")),
    email && !broken && setting("Dossier des photos", folder ? folder.name : "Aucun dossier choisi", me.owner && el("button", { type: "button", class: folder ? "" : "primary", onclick: () => openFolders() }, folder ? "Changer" : "Choisir le dossier")),
  ].filter(Boolean));
}
$("add-google").addEventListener("click", async () => {
  try { location.href = (await api("/api/google/start", {})).url; } catch (e) { alertUser(e.message); }
});
let trail = [];
function openFolders() {
  trail = [{ id: "root", name: "Mon Drive" }];
  $("folders").showModal();
  readFolder();
}
async function readFolder() {
  const here = trail.at(-1);
  $("folders-path").textContent = trail.map((f) => f.name).join(" › ");
  $("folders-state").textContent = "Lecture du dossier…";
  $("folders-use").disabled = true;
  $("folders-list").replaceChildren();
  const into = (f) => el("button", { type: "button", class: "found", onclick: () => { trail.push(f); readFolder(); } }, f.name);
  try {
    const { folders, photos } = await api(`/api/google/folders?${new URLSearchParams({ parent: here.id })}`, undefined, "GET");
    if (here !== trail.at(-1)) return;
    $("folders-list").replaceChildren(...[
      trail.length > 1 && el("button", { type: "button", class: "found", onclick: () => { trail.pop(); readFolder(); } }, "‹ Retour"),
      ...folders.map(into), trail.length === 1 && into({ id: "shared", name: "Partagés avec moi" })].filter(Boolean));
    $("folders-state").textContent = here.id === "shared" ? "Ouvrez un dossier partagé." : `${photos >= 1000 ? "Plus de 1 000" : photos || "Aucune"} photo${photos > 1 ? "s" : ""} ici. Celles des sous-dossiers seront aussi affichées.`;
    $("folders-use").disabled = here.id === "shared";
  } catch (e) {
    $("folders-state").textContent = e.message;
    if (trail.length > 1) $("folders-list").replaceChildren(el("button", { type: "button", class: "found", onclick: () => { trail.pop(); readFolder(); } }, "‹ Retour"));
  }
}
$("folders-cancel").addEventListener("click", () => $("folders").close());
$("folders-use").addEventListener("click", async () => {
  $("folders-use").disabled = true;
  $("folders-state").textContent = "Recherche des photos…";
  try {
    const { photos } = await api("/api/google/folder", { id: trail.at(-1).id });
    show.forget();
    if (photos && localStorage.getItem("sleep-photos") === null) { localStorage.setItem("sleep-photos", "yes"); $("sleep-photos").checked = true; }
    $("folders").close();
    await loadGoogle();
    reply(photos ? `${plural(photos, "photo trouvée", "photos trouvées")}. Réglez leur affichage dans Veilles.` : "Aucune photo dans ce dossier.");
  } catch (e) { $("folders-state").textContent = e.message; $("folders-use").disabled = false; }
});
// Retour de la page de connexion Google
async function googleReturn() {
  const end = location.hash.split("/")[2];
  if (!end?.startsWith("google")) return;
  history.replaceState(null, "", "#reglages/connexions");
  if (end === "google-erreur") return api("/api/google/problem", undefined, "GET").then((r) => alertUser(r.detail), (e) => alertUser(e.message));
  if (!google.folder) openFolders();
}
if (sessionStorage.getItem("veille")) sleep(sessionStorage.getItem("veille") === "photos" ? "photos" : undefined);

// Sur une tablette, l'écran ne doit pas s'éteindre tout seul.
let lock = null;
async function keepAwake() {
  if (!navigator.wakeLock || !matchMedia("(pointer: coarse)").matches || document.hidden || (lock && !lock.released)) return;
  try { lock = await navigator.wakeLock.request("screen"); } catch { /* refusé, par exemple batterie faible */ }
}
keepAwake();
addEventListener("pointerdown", keepAwake);
$("tempo-on").checked = tempoOn();
$("tempo-on").addEventListener("change", () => { localStorage.setItem("tempo", $("tempo-on").checked ? "yes" : "no"); render(); });
$("fullscreen").closest(".setting").hidden = !document.documentElement.requestFullscreen;
$("fullscreen").addEventListener("click", () => (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen()).catch(() => {}));

// ---------- Navigation ----------
const TITLES = { accueil: "Maison", energie: "Énergie", compteur: "Compteur", programmes: "Programmes", programme: "Programme", meteo: "Météo", appareils: "Appareils", reglages: "Paramètres" };
const SLIDES = ["accueil", "energie", "meteo"];
function markView() {
  document.body.dataset.view = view;  // choisit les couleurs, voir style.css
  for (const link of document.querySelectorAll("footer a")) {
    const id = link.hash.slice(1);
    if (id === view || (id === "energie" && view === "compteur") || (id === "accueil" && view.startsWith("programme"))) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  }
  $("title").textContent = TITLES[view];
  document.title = `${TITLES[view]} · Maison`;
}
function navigate() {
  pressing = false;
  const [wanted, id] = location.hash.slice(1).split("/");
  view = TITLES[wanted] && (wanted !== "compteur" || id) ? wanted : "accueil";
  if (view === "compteur") {
    try { chosen = decodeURIComponent(id); } catch { chosen = id; }
    unit = "day";
    at = nowAt();
  }
  if (view === "reglages") openPart(id);
  if (view === "programme") openEditor(id ? decodeURIComponent(id) : "");
  const slide = SLIDES.indexOf(view), shown = !$("slider").hidden;
  $("slider").hidden = slide < 0;
  $("title").classList.toggle("unseen", slide >= 0);
  for (const page of ["compteur", "programmes", "programme", "appareils", "reglages"]) $(page).hidden = page !== view;
  markView();
  document.querySelector("main").scrollTop = 0;
  render();
  if (slide >= 0) $("slider").scrollTo({ left: slide * $("slider").clientWidth, behavior: shown ? "smooth" : "instant" });
}
addEventListener("hashchange", navigate);
// Glissement du doigt d'un écran à l'autre
let sliding = 0;
$("slider").addEventListener("scroll", () => {
  const near = SLIDES[Math.round($("slider").scrollLeft / $("slider").clientWidth)];
  if (near && !$("slider").hidden) document.body.dataset.view = near;
  clearTimeout(sliding);
  sliding = setTimeout(() => {
    if ($("slider").hidden) return;
    const next = SLIDES[Math.round($("slider").scrollLeft / $("slider").clientWidth)];
    if (!next || next === view) return;
    view = next;
    history.replaceState(null, "", `#${view}`);
    markView();
  }, 120);
});
let resizing = 0;
addEventListener("resize", () => { clearTimeout(resizing); resizing = setTimeout(() => {
  if (SLIDES.includes(view)) $("slider").scrollTo({ left: SLIDES.indexOf(view) * $("slider").clientWidth, behavior: "instant" });
  render();
}, 150); });
// Version claire ou sombre
const dark = () => (localStorage.getItem("theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark";
const applyTheme = () => { document.documentElement.style.colorScheme = dark() ? "dark" : "light"; };
const setTheme = (theme) => { localStorage.setItem("theme", theme); applyTheme(); pressing = false; render(); };
$("invert").addEventListener("click", () => setTheme(dark() ? "light" : "dark"));
$("theme").addEventListener("click", (e) => { if (e.target.value) setTheme(e.target.value); });
document.addEventListener("fullscreenchange", () => { $("fullscreen").textContent = document.fullscreenElement ? "Quitter" : "Activer"; });
applyTheme();
loadMe().then(loadGoogle).then(googleReturn);
shellyReturn();
navigate();
refresh();
startEar();
// Toutes les 2 secondes ; une fois par minute pendant le défilement des photos, pour ménager la batterie.
setInterval(() => { if (!document.hidden && (stage !== "photos" || Date.now() - refreshedAt >= 60000)) refresh(); }, 2000);
document.addEventListener("visibilitychange", () => { if (document.hidden) return stopEar(); lastActivity = Date.now(); keepAwake(); startEar(); refresh(); });
