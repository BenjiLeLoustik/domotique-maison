import asyncio
import hashlib
import ipaddress
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import AfterValidator, BaseModel, Field, StringConstraints, model_validator

from . import ear, voice
from .auth import COOKIE, LIFE, Auth, matches, secret, suggestion
from .db import Db
from .energy import Energy
from .hub import Hub
from .photos import RETURN, Photos, SignIn, client as google_client
from .providers import ChoiceNeeded, ProviderError, server_of
from .store import Store
from .tempo import Tempo
from .weather import Weather

# httpx écrit l'URL complète des requêtes, donc la clé Shelly : on le fait taire.
logging.getLogger("httpx").setLevel(logging.WARNING)

log = logging.getLogger("uvicorn.error")
STATIC = Path(__file__).parent / "static"
# Change à chaque mise à jour de l'interface : les pages déjà ouvertes se rechargent.
VERSION = hashlib.sha256(b"".join(f.read_bytes() for f in sorted(STATIC.iterdir()))).hexdigest()[:12]
# Appareils joints par leur adresse locale : à n'activer que chez soi. Sur un serveur public, un inconnu
# pourrait sinon faire interroger le réseau interne du serveur.
LOCAL = os.environ.get("LOCAL_DEVICES") == "1"
MAX_HOMES, MAX_MEMBERS, MAX_ACCOUNTS, MAX_PROGRAMS = 100, 20, 10, 50
hearing = asyncio.Semaphore(2)
# Google ne revient que vers une adresse publique ou « localhost » : sur un PC, la connexion se fait par cette dernière.
BACK = (os.environ.get("GOOGLE_BACK") or os.environ.get("SITE", "")).rstrip("/")
sign_ins = SignIn()
hashing = asyncio.Semaphore(2)  # chaque calcul occupe 32 Mo


class House:
    """Tout ce qui appartient à une maison. Rien n'est partagé entre deux maisons."""

    def __init__(self, db: Db, home: str):
        self.hub = Hub(Store(db, home), Energy(db, home))
        self.weather = Weather(self.hub.store)
        self.photos = Photos(self.hub.store)
        self.ears: dict[str, ear.Listener] = {}
        self.hub.start()
        self.reader = asyncio.create_task(self.weather.run())

    async def stop(self) -> None:
        self.reader.cancel()
        await self.weather.http.aclose()
        await self.photos.http.aclose()
        await self.hub.stop()


auth: Auth
tempo: Tempo
houses: dict[str, House] = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    global auth, tempo
    auth = Auth(Db(os.environ.get("DATA_DIR", "data")))
    houses.clear()
    houses.update({home: House(auth.db, home) for home in auth.homes()})
    tempo = Tempo()
    colors = asyncio.create_task(tempo.run())
    yield
    colors.cancel()
    await tempo.http.aclose()
    await asyncio.gather(*(h.stop() for h in houses.values()))


app = FastAPI(title="Domotique maison", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


PUBLIC = {"/healthz", "/connexion", "/confidentialite", "/api/login", "/api/register", "/api/reset", "/connexion.js", "/style.css", "/icon.svg", "/manifest.json"}


def set_cookie(response: Response, token: str) -> None:
    # « lax » et non « strict » : la page de connexion Shelly doit pouvoir revenir ici.
    response.set_cookie(COOKIE, token, max_age=LIFE, secure=True, httponly=True, samesite="lax")


@app.middleware("http")
async def guard(request: Request, call_next):
    token = request.cookies.get(COOKIE, "")
    session = auth.check(token)
    if not session and request.url.path not in PUBLIC:
        if request.url.path == "/":
            return RedirectResponse("/connexion", 303, {"Cache-Control": "no-store"})
        return JSONResponse({"detail": "Connectez-vous."}, 401)
    request.state.user = session and session[0]
    # Un autre site ouvert dans le navigateur ne peut pas ajouter cet en-tête : il ne peut rien commander.
    if request.method not in ("GET", "HEAD") and request.headers.get("x-domotique") != "1":
        return JSONResponse({"detail": "Requête refusée."}, 403)
    response = await call_next(request)
    if session and session[1] and request.url.path not in ("/api/login", "/api/register", "/api/reset", "/api/logout", "/api/password", "/api/leave"):
        set_cookie(response, token)
    response.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api/") else "no-cache"
    response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


async def signed_in(request: Request) -> dict:
    if not request.state.user:
        raise HTTPException(401, "Connectez-vous.")
    return request.state.user


async def owner(user: Annotated[dict, Depends(signed_in)]) -> dict:
    if not user["owner"]:
        raise HTTPException(403, "Seul le propriétaire de la maison peut faire cela.")
    return user


async def own_house(user: Annotated[dict, Depends(signed_in)]) -> House:
    """La seule porte d'entrée vers une maison : celle de la personne connectée."""
    return houses[user["home"]]


User = Annotated[dict, Depends(signed_in)]
Owner = Annotated[dict, Depends(owner)]
Mine = Annotated[House, Depends(own_house)]


@app.exception_handler(ProviderError)
async def provider_error(_: Request, e: ProviderError):
    if isinstance(e, ChoiceNeeded):
        return JSONResponse({"detail": str(e), "choices": e.choices}, 409)
    return JSONResponse({"detail": str(e)}, 400)


def local_ip(v: str) -> str:
    try:
        ip = ipaddress.IPv4Address(v)
    except ValueError:
        raise ValueError("adresse IP invalide") from None
    if not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        raise ValueError("adresse hors du réseau local")
    return v


def shelly_server(v: str) -> str:
    host = re.sub(r"^https?://", "", v.lower()).split("/")[0].split(":")[0]
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.shelly\.cloud", host):
        raise ValueError("serveur inattendu (exemple : shelly-12-eu.shelly.cloud)")
    return host


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Optional_ = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
Secret = Annotated[str, StringConstraints(min_length=1, max_length=500)]
LocalIP = Annotated[Text, AfterValidator(local_ip)]


class TahomaCloud(BaseModel):
    type: Literal["tahoma_cloud"]
    username: Text
    password: Secret
    gateway: Optional_ = ""


class TahomaLocal(BaseModel):
    type: Literal["tahoma_local"]
    host: LocalIP
    pin: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\d{4}-\d{4}-\d{4}$")]
    token: Text


class ShellyCloudAccount(BaseModel):
    type: Literal["shelly_cloud"]
    server: Annotated[Text, AfterValidator(shelly_server)]
    auth_key: Text
    device_ids: Optional_ = ""


class ShellyLogin(BaseModel):
    """`code` : autorisation renvoyée par la page de connexion de Shelly."""
    type: Literal["shelly_account"]
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class ShellyLocalAccount(BaseModel):
    type: Literal["shelly_local"]
    host: LocalIP
    username: Optional_ = ""
    password: Annotated[str, StringConstraints(max_length=500)] = ""


class DemoAccount(BaseModel):
    type: Literal["demo"]


Account = Annotated[TahomaCloud | TahomaLocal | ShellyCloudAccount | ShellyLogin | ShellyLocalAccount | DemoAccount,
                    Field(discriminator="type")]


class CommandIn(BaseModel):
    devices: Annotated[list[str], Field(min_length=1, max_length=100)]
    action: str
    value: int | None = Field(None, ge=0, le=100)


class VoiceIn(BaseModel):
    texts: Annotated[list[Annotated[str, StringConstraints(max_length=300)]], Field(min_length=1, max_length=5)]
    context: Annotated[str, StringConstraints(max_length=300)] = ""
    confirmed: bool = False

    @model_validator(mode="before")
    @classmethod
    def old_page(cls, data):
        """Un onglet ouvert avant la mise à jour envoie encore `text`."""
        if isinstance(data, dict) and "texts" not in data and isinstance(data.get("text"), str):
            return {**data, "texts": [data["text"]]}
        return data


class Step(BaseModel):
    device: str
    action: Literal["open", "close", "my", "position", "on", "off", "brightness"]
    value: Annotated[int, Field(ge=0, le=100)] | None = None

    @model_validator(mode="after")
    def needs_value(self):
        if self.action in ("position", "brightness") and self.value is None:
            raise ValueError("Il manque une valeur entre 0 et 100")
        return self


class ProgramIn(BaseModel):
    id: str = ""
    name: Text
    steps: Annotated[list[Step], Field(min_length=1, max_length=100)]
    time: Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")] | None = None
    days: list[Annotated[int, Field(ge=0, le=6)]] = []


class PlaceIn(BaseModel):
    name: Text
    latitude: Annotated[float, Field(ge=-90, le=90)]
    longitude: Annotated[float, Field(ge=-180, le=180)]


class SceneIn(BaseModel):
    id: str


class OverrideIn(BaseModel):
    device: str
    name: Text
    room: Optional_ = ""
    kind: Literal["cover", "light", "switch", "gate", "lock", "sensor", "meter"]
    hidden: bool = False


@app.get("/healthz")
async def healthz():
    return {"ok": True}


def mail(v: str) -> str:
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v):
        raise ValueError("adresse invalide")
    return v


def network(v: str) -> str:
    try:
        net = ipaddress.ip_network(v.strip(), strict=False)
    except ValueError:
        raise ValueError(f"« {v} » n'est pas une adresse IP") from None
    if net.prefixlen < (8 if net.version == 4 else 32):
        raise ValueError(f"« {v} » est trop large")
    return str(net.network_address) if net.num_addresses == 1 else str(net)


NewPassword = Annotated[str, StringConstraints(min_length=12, max_length=200)]


class Login(BaseModel):
    email: Annotated[str, StringConstraints(max_length=254)]
    password: Annotated[str, StringConstraints(max_length=200)]


Token = Annotated[str, StringConstraints(max_length=100)]


class Register(BaseModel):
    email: Annotated[str, StringConstraints(strip_whitespace=True, max_length=254), AfterValidator(mail)]
    password: NewPassword
    invitation: Token = ""


class Reset(BaseModel):
    token: Token
    password: NewPassword


class Leave(BaseModel):
    current: Annotated[str, StringConstraints(max_length=200)]


class PasswordChange(BaseModel):
    current: Annotated[str, StringConstraints(max_length=200)]
    password: NewPassword


class Network(BaseModel):
    on: bool
    allowed: Annotated[list[Annotated[str, StringConstraints(max_length=60), AfterValidator(network)]], Field(max_length=20)]


def client_ip(request: Request) -> str:
    # Le proxy ajoute la vraie adresse en dernier ; ce qui précède peut être inventé par le visiteur.
    forwarded = request.headers.get("x-forwarded-for", "").rpartition(",")[2].strip()
    return forwarded or (request.client.host if request.client else "")


async def make_secret(password: str) -> dict:
    async with hashing:
        return await asyncio.to_thread(secret, password)


async def verify(request: Request, email: str, password: str, refusal: str, status: int) -> tuple[str, dict]:
    ip = client_ip(request)
    if not auth.logins.take(ip):
        raise HTTPException(429, "Trop d'essais. Réessayez dans 15 minutes.")
    uid, user = auth.find(email)
    async with hashing:
        good = await asyncio.to_thread(matches, user, password)
    if not good:
        log.warning("Mot de passe refusé depuis %s", ip)
        raise HTTPException(status, refusal)
    auth.logins.forgive(ip)
    return uid, user


def check_network(home: str, request: Request) -> None:
    """Ne vise que les nouvelles connexions : un appareil déjà connecté fonctionne depuis n'importe quel réseau."""
    if not auth.admits(home, client_ip(request)):
        raise HTTPException(403, "Cette maison n'accepte pas de nouvel appareil depuis cette connexion internet.")


@app.get("/connexion")
def login_page():
    return FileResponse(STATIC / "connexion.html")


@app.get("/confidentialite")
def privacy_page():
    return FileResponse(STATIC / "confidentialite.html")


@app.post("/api/login")
async def login(body: Login, request: Request, response: Response):
    uid, user = await verify(request, body.email, body.password, "E-mail ou mot de passe incorrect.", 401)
    check_network(user["home"], request)
    set_cookie(response, auth.open(uid))
    return {"ok": True}


@app.post("/api/register", status_code=201)
async def register(body: Register, request: Request, response: Response):
    if not auth.signups.take(client_ip(request)):
        raise HTTPException(429, "Trop de créations de compte. Réessayez dans une heure.")
    keys = await make_secret(body.password)
    # Plus aucune attente à partir d'ici : deux demandes simultanées ne peuvent pas se croiser.
    home = None
    if body.invitation:
        if not (link := auth.link("invite", body.invitation)):
            raise HTTPException(410, "Cette invitation a déjà servi ou a expiré. Demandez-en une nouvelle.")
        home = link["home"]
        check_network(home, request)
        if len(auth.members(home)) >= MAX_MEMBERS:
            raise HTTPException(409, "Cette maison a déjà trop de membres.")
    elif len(houses) >= MAX_HOMES:
        raise HTTPException(409, "Le site n'accepte plus de nouvelle maison.")
    if auth.find(body.email)[1]:
        raise HTTPException(409, "Un compte existe déjà avec cet e-mail.")
    uid, home = auth.create(body.email, keys, home)
    if body.invitation:
        auth.burn(body.invitation)
    if home not in houses:
        houses[home] = House(auth.db, home)
    set_cookie(response, auth.open(uid))
    return {"ok": True}


@app.post("/api/reset")
async def reset(body: Reset, response: Response):
    if not auth.link("reset", body.token):
        raise HTTPException(410, "Ce lien a déjà servi ou a expiré.")
    keys = await make_secret(body.password)
    link = auth.link("reset", body.token)
    if not link or link["user"] not in auth.users():
        raise HTTPException(410, "Ce lien a déjà servi ou a expiré.")
    auth.burn(body.token)
    auth.set_password(link["user"], keys)
    set_cookie(response, auth.open(link["user"]))
    return {"ok": True}


@app.post("/api/password")
async def change_password(body: PasswordChange, user: User, request: Request, response: Response):
    await verify(request, user["email"], body.current, "Le mot de passe actuel est incorrect.", 400)
    keys = await make_secret(body.password)
    if user["id"] not in auth.users():
        raise HTTPException(401, "Connectez-vous.")
    auth.set_password(user["id"], keys)  # déconnecte tous ses appareils
    set_cookie(response, auth.open(user["id"]))  # sauf celui-ci
    return {"ok": True}


@app.post("/api/network")
async def set_network(body: Network, user: Owner):
    allowed = list(dict.fromkeys(body.allowed))
    if body.on and not allowed:
        raise HTTPException(400, "Ajoutez au moins une adresse.")
    auth.set_network(user["home"], body.on, allowed)
    return {"ok": True}


@app.post("/api/invite")
async def invite(user: Owner):
    return {"token": auth.make_link("invite", user["home"], 7 * 86400)}


@app.delete("/api/members/{member}")
async def remove_member(member: str, user: Owner):
    if member == user["id"] or member not in auth.members(user["home"]):
        raise HTTPException(404, "Personne inconnue.")
    auth.remove(member)
    return {"ok": True}


def forget_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="lax")


@app.post("/api/leave")
async def leave(body: Leave, user: User, request: Request, response: Response):
    """Supprime le compte ; si c'est celui du propriétaire, la maison entière et l'accès de ses invités."""
    await verify(request, user["email"], body.current, "Le mot de passe est incorrect.", 400)
    if user["owner"]:
        if house := houses.pop(user["home"], None):
            await house.stop()
        auth.forget_home(user["home"])
    else:
        auth.remove(user["id"])
    forget_cookie(response)
    return {"ok": True}


@app.post("/api/logout")
async def logout(user: User, request: Request, response: Response, everywhere: bool = False):
    if everywhere:
        auth.db.close_sessions(user["id"])
    else:
        auth.close(request.cookies.get(COOKIE, ""))
    forget_cookie(response)
    return {"ok": True}


@app.get("/api/me")
async def me(user: User, request: Request):
    base = {"email": user["email"], "owner": user["owner"], "local": LOCAL}
    if not user["owner"]:
        return base
    return {**base, "ip": suggestion(client_ip(request)), "network": auth.network(user["home"]),
            "members": [{"id": i, "email": u["email"]} for i, u in auth.members(user["home"]).items() if i != user["id"]]}


@app.get("/api/state")
async def state(user: User, house: Mine):
    return {"version": VERSION, "accounts": [a if user["owner"] else {**a, "detail": ""} for a in house.hub.accounts()], "devices": house.hub.devices(hidden=True), "scenes": house.hub.scenes(),
            "boxes": house.hub.boxes(), "programs": house.hub.programs(), "weather": house.weather.report(), "tempo": tempo.report()}


@app.get("/api/energy")
async def energy(house: Mine):
    return house.hub.meters()


@app.get("/api/history")
async def history(id: str, unit: Literal["day", "month", "year"], at: str, house: Mine):
    shape, rest = {"day": (r"\d{4}-\d\d-\d\d", ""), "month": (r"\d{4}-\d\d", "-01"), "year": (r"\d{4}", "-01-01")}[unit]
    try:
        if not re.fullmatch(shape, at, re.ASCII):
            raise ValueError
        date.fromisoformat(at + rest)
    except ValueError:
        raise HTTPException(422, "Date illisible.") from None
    if not any(d["id"] == id for d in house.hub.devices(hidden=True)):
        raise HTTPException(404, "Compteur introuvable.")
    return await house.hub.history(id, unit, at)


@app.post("/api/accounts", status_code=201)
async def add_account(account: Account, _: Owner, house: Mine):
    data = account.model_dump()
    if data["type"].endswith("_local") and not LOCAL:
        raise HTTPException(400, "Les adresses locales ne sont pas accessibles depuis ce serveur. Utilisez la connexion par compte.")
    if len(house.hub.links) >= MAX_ACCOUNTS:
        raise HTTPException(409, "Trop de comptes connectés.")
    if data["type"] == "shelly_account":
        data["server"] = server_of(data["code"])
        old = [i for i, x in house.hub.links.items() if x.account["type"] == "shelly_account"]
        await house.hub.add(data)  # se reconnecter remplace l'ancienne autorisation
        for account_id in old:
            await house.hub.remove(account_id)
        return {"ok": True}
    for field in ("username", "host", "server"):
        if data.get(field) and any(a["type"] == data["type"] and a.get(field) == data[field]
                                   and a.get("gateway") == data.get("gateway") for a in house.hub.store.accounts):
            raise HTTPException(409, "Ce compte est déjà ajouté.")
    if data["type"] == "demo" and any(a["type"] == "demo" for a in house.hub.store.accounts):
        raise HTTPException(409, "La maison fictive est déjà ajoutée.")
    await house.hub.add(data)
    return {"ok": True}


def known(house: House, account_id: str) -> str:
    if account_id not in house.hub.links:
        raise HTTPException(404, "Compte inconnu.")
    return account_id


@app.delete("/api/accounts/{account_id}")
async def remove_account(account_id: str, _: Owner, house: Mine):
    await house.hub.remove(known(house, account_id))
    return {"ok": True}


@app.post("/api/accounts/{account_id}/reconnect")
async def reconnect(account_id: str, _: Owner, house: Mine):
    await house.hub.reconnect(known(house, account_id))
    return {"ok": True}


@app.post("/api/command")
async def command(c: CommandIn, house: Mine):
    await house.hub.execute([(d, c.action, c.value) for d in c.devices])
    return {"ok": True}


@app.post("/api/scene")
async def scene(s: SceneIn, house: Mine):
    await house.hub.run_scene(s.id)
    return {"ok": True}


@app.post("/api/programs")
async def save_program(p: ProgramIn, house: Mine):
    if p.time and not p.days:
        raise HTTPException(422, "Choisissez au moins un jour.")
    if len({s.device for s in p.steps}) != len(p.steps):
        raise HTTPException(422, "Un appareil est présent deux fois.")
    if not p.id and len(house.hub.store.programs) >= MAX_PROGRAMS:
        raise HTTPException(409, "Trop de programmes.")
    return {"id": house.hub.save_program(p.model_dump())}


@app.delete("/api/programs/{program_id}")
async def delete_program(program_id: str, house: Mine):
    house.hub.delete_program(program_id)
    return {"ok": True}


@app.get("/api/places")
async def places(q: Annotated[str, Query(min_length=2, max_length=80)], house: Mine):
    return await house.weather.search(q)


@app.post("/api/place")
async def choose_place(p: PlaceIn, house: Mine):
    await house.weather.choose(p.model_dump())
    return {"ok": True}


@app.delete("/api/place")
async def forget_place(house: Mine):
    await house.weather.choose(None)
    return {"ok": True}


@app.post("/api/override")
async def override(o: OverrideIn, house: Mine):
    if o.device not in {d["id"] for d in house.hub.devices(hidden=True)}:
        raise HTTPException(404, "Appareil inconnu.")
    house.hub.store.overrides[o.device] = o.model_dump(exclude={"device"})
    house.hub.store.save()
    return {"ok": True}


def outside(house: House) -> list[dict]:
    """La météo, vue par la voix comme une sonde de plus."""
    report = house.weather.report()
    if not report or report["temperature"] is None:
        return []
    return [{"id": "meteo", "name": "Extérieur", "room": "", "kind": "sensor", "caps": [], "available": True,
             "state": {"temperature": report["temperature"]}}]


Keyword = Annotated[str, Query(min_length=1, max_length=30)]


@app.get("/api/keyword")
async def check_keyword(word: Keyword, _: User):
    return {"unknown": await asyncio.to_thread(ear.unknown, word)}


@app.post("/api/listen")
async def listen(request: Request, house: Mine, keyword: Keyword, id: Annotated[str, Query(pattern="^[a-z0-9]{8,32}$")],
                 start: bool = False, end: bool = False, awake: bool = False):
    """Un morceau de la voix en cours (16 kHz, mono, flottants). `id` : l'écran qui écoute.
    Rien n'est enregistré ni commandé ici : la réponse est un texte."""
    raw = bytearray()
    async for part in request.stream():
        raw += part
        if len(raw) > ear.LONGEST * 4:
            raise HTTPException(413, "Son trop long.")
    sound = np.clip(np.nan_to_num(np.frombuffer(bytes(raw[:len(raw) // 4 * 4]), "<f4").astype(float)), -1, 1) * 32767
    devices, scenes = house.hub.devices() + outside(house), house.hub.scenes()
    known = (*((d["kind"], d["name"], d["room"] or "") for d in devices), *(("scene", s["name"], "") for s in scenes))
    listener = house.ears.get(id)
    if listener and listener.busy:
        raise HTTPException(429, "Trop de sons à la fois.")
    if not start and not listener:
        return {"done": True, "wake": False, "text": ""}

    def work():
        nonlocal listener
        if start:
            if not listener or (listener.keyword, listener.house) != (keyword, known):
                listener = ear.Listener(keyword, known)
            listener.start(awake)
            house.ears.pop(id, None)
            while len(house.ears) >= 4:
                house.ears.pop(next(iter(house.ears)))
            house.ears[id] = listener
        listener.busy = True
        try:
            return listener.feed(sound, end, lambda text: voice.sure(text, devices, scenes))
        finally:
            listener.busy = False
    async with hearing:
        return await asyncio.to_thread(work)


# ---------- Photos de la veille ----------
FolderId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{4,100}$")]


class FolderIn(BaseModel):
    id: FolderId


@app.get("/api/google")
async def google(_: User, house: Mine):
    return {"ready": google_client(auth.db) is not None, "back": BACK, **house.photos.report()}


@app.post("/api/google/start")
async def google_start(user: Owner, request: Request):
    if not (key := google_client(auth.db)):
        raise HTTPException(400, "La clé Google n'est pas encore installée sur le serveur.")
    if request.headers.get("origin") != BACK:
        raise HTTPException(409, f"Google n'accepte pas cette adresse. Ouvrez {BACK}, connectez-vous, puis connectez Google depuis là. Une seule fois suffit.")
    return {"url": sign_ins.begin(key, user["id"], BACK + RETURN)}


@app.get(RETURN)
async def google_return(user: Owner, house: Mine, state: str = "", code: str = "", error: str = ""):
    try:
        started = sign_ins.finish(state, user["id"])
        if error or not code:
            raise ProviderError("Connexion Google annulée.")
        await house.photos.connect(google_client(auth.db) or {"id": "", "secret": ""}, code, started["proof"], started["back"])
    except ProviderError as e:
        house.photos.problem = str(e)
        return RedirectResponse("/#reglages/connexions/google-erreur", 303)
    return RedirectResponse("/#reglages/connexions/google", 303)


@app.get("/api/google/problem")
async def google_problem(_: Owner, house: Mine):
    return {"detail": house.photos.problem or "Connexion Google impossible."}


@app.delete("/api/google")
async def google_stop(_: Owner, house: Mine):
    await house.photos.disconnect()
    return {"ok": True}


@app.get("/api/google/folders")
async def google_folders(_: Owner, house: Mine, parent: FolderId = "root"):
    return await house.photos.folders(parent, google_client(auth.db))


@app.post("/api/google/folder")
async def google_folder(f: FolderIn, _: Owner, house: Mine):
    await house.photos.choose(f.id, google_client(auth.db))
    return {"photos": len(await house.photos.list(google_client(auth.db)))}


@app.get("/api/photos")
async def photo_list(_: User, house: Mine):
    return {"photos": await house.photos.list(google_client(auth.db))}


@app.get("/api/photos/{photo}")
async def photo(photo: FolderId, _: User, house: Mine, size: Annotated[int, Query(ge=400, le=2560)] = 1920):
    body, kind = await house.photos.image(photo, size, google_client(auth.db))
    return Response(body, media_type=kind)


@app.post("/api/voice")
async def say(v: VoiceIn, house: Mine):
    r = voice.hear(v.texts, v.context, house.hub.devices() + outside(house), house.hub.scenes())
    if not r.ok and not r.refused:
        log.info("Voix non comprise")  # sans le texte : il appartient à la maison
    if r.confirm and not v.confirmed:
        return {"ok": True, "confirm": True, "reply": f"{r.reply} Je confirme ?"}
    if r.commands:
        await house.hub.execute(r.commands)
    for s in r.scenes:
        await house.hub.run_scene(s)
    # Une question (« Lequel ? ») attend une suite.
    return {"ok": r.ok, "confirm": False, "reply": r.reply, "question": not r.ok and "?" in r.reply}


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


app.mount("/", StaticFiles(directory=STATIC))
