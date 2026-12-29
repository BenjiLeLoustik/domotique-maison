const theme = localStorage.getItem("theme");
if (theme) document.documentElement.style.colorScheme = theme;
const form = document.getElementById("login"), error = document.getElementById("error"), button = form.querySelector("button");
let creating = false;
fetch("/api/login").then((r) => r.json()).then(({ account }) => {
  if (account) return;
  creating = true;
  document.title = button.textContent = "Créer le compte";
  document.getElementById("intro").hidden = document.getElementById("again").hidden = false;
  form.password.autocomplete = "new-password";
  form.password.minLength = 12;
  form.password.placeholder = "12 caractères au moins";
  form.again.required = true;
}).catch(() => { error.textContent = "L'application ne répond pas."; });
form.addEventListener("submit", async (e) => {
  e.preventDefault();
  error.textContent = "";
  if (creating && form.password.value !== form.again.value) { error.textContent = "Les deux mots de passe sont différents."; return; }
  button.disabled = true;
  try {
    const r = await fetch(creating ? "/api/register" : "/api/login", {
      method: "POST", headers: { "Content-Type": "application/json", "X-Domotique": "1" },
      body: JSON.stringify({ email: form.email.value, password: form.password.value }),
    });
    if (r.ok) return location.replace("/");
    if (r.status === 403) { error.textContent = "Cette connexion internet n'est pas autorisée."; button.disabled = false; return; }
    const { detail } = await r.json().catch(() => ({}));
    error.textContent = typeof detail === "string" ? detail : "Vérifiez l'e-mail et le mot de passe (12 caractères au moins).";
    form.password.select();
  } catch { error.textContent = "L'application ne répond pas."; }
  button.disabled = false;
});
