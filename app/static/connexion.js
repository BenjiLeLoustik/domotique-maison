const theme = localStorage.getItem("theme");
if (theme) document.documentElement.style.colorScheme = theme;
const $ = (id) => document.getElementById(id);
const form = $("login"), error = $("error"), button = $("send"), tabs = [...$("tabs").children];
// Le jeton est après le « # » : il n'est ni envoyé au serveur avec la page, ni gardé dans ses journaux.
const [, kind, token] = /^#(invitation|secours)=([\w-]+)$/.exec(location.hash) || [];
const MODES = {
  login: { title: "Se connecter", path: "/api/login" },
  register: { title: "Créer mon compte", path: "/api/register", intro: "Vous créez votre propre maison, séparée de celles des autres." },
  invitation: { title: "Rejoindre la maison", path: "/api/register", intro: "Vous êtes invité à piloter une maison. Choisissez votre e-mail et votre mot de passe." },
  secours: { title: "Enregistrer", path: "/api/reset", intro: "Choisissez votre nouveau mot de passe." },
};
let mode;
function show(next) {
  mode = next;
  const { title, intro } = MODES[mode], fresh = mode !== "login";
  document.title = button.textContent = title;
  $("intro").textContent = intro || "";
  $("intro").hidden = !intro;
  $("tabs").hidden = Boolean(kind);
  for (const t of tabs) t.setAttribute("aria-pressed", String(t.value === mode));
  $("mail").hidden = form.email.disabled = mode === "secours";
  $("again").hidden = form.again.disabled = !fresh;
  form.password.autocomplete = fresh ? "new-password" : "current-password";
  form.password.placeholder = fresh ? "12 caractères au moins" : "";
  if (fresh) form.password.minLength = 12; else form.password.removeAttribute("minlength");
  error.textContent = "";
}
for (const t of tabs) t.addEventListener("click", () => show(t.value));
addEventListener("hashchange", () => location.reload());
show(kind || "login");
form.addEventListener("submit", async (e) => {
  e.preventDefault();
  error.textContent = "";
  const password = form.password.value;
  if (mode !== "login" && password !== form.again.value) { error.textContent = "Les deux mots de passe sont différents."; return; }
  const body = mode === "secours" ? { token, password } : { email: form.email.value, password };
  if (mode === "invitation") body.invitation = token;
  button.disabled = true;
  try {
    const r = await fetch(MODES[mode].path, {
      method: "POST", headers: { "Content-Type": "application/json", "X-Domotique": "1" }, body: JSON.stringify(body),
    });
    if (r.ok) return location.replace("/");
    const { detail } = await r.json().catch(() => ({}));
    error.textContent = typeof detail === "string" ? detail : "Vérifiez l'e-mail et le mot de passe (12 caractères au moins).";
  } catch { error.textContent = "L'application ne répond pas."; }
  button.disabled = false;
});
