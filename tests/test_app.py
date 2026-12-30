import wave
from pathlib import Path
import numpy as np
import time
import asyncio
import base64
import json
import stat
from datetime import UTC, datetime

import httpx
import pytest
from aiohttp import web
from fastapi.testclient import TestClient
from pyoverkiz.converter import converter
from pyoverkiz.models import Setup

from app import main, voice
from app import ear, photos, tempo
from app.auth import Auth, mark, matches, secret
from app.db import Db
from app.energy import TZ, Energy
from app.hub import Hub, Link
from app.motion import Motion
from app.providers import AuthError, ProviderError, ShellyAccount, ShellyCloud, ShellyLocal, Unconfirmed, server_of
from app.providers.demo import Demo
from app.providers.shelly import box_info, parse, read_history
from app.store import Store
from app.weather import Weather
from app.providers.tahoma import BoxResolver, normalize, to_command

HOUSE = Demo({}).devices()
SCENES = Demo({}).scenes()


def ids(text, devices=HOUSE):
    r = voice.understand(text, devices, SCENES)
    return sorted(r.commands, key=lambda c: c[0]), r


@pytest.mark.parametrize("text,expected", [
    ("Ouvre les volets du salon", [("v1", "open", None), ("v2", "open", None)]),
    ("ferme tous les volets", [("v1", "close", None), ("v2", "close", None), ("v3", "close", None)]),
    ("Ferme le volet de la chambre", [("v3", "close", None)]),
    ("mets les volets du salon à 50 %", [("v1", "position", 50), ("v2", "position", 50)]),
    ("ouvre la baie vitrée à trente pour cent", [("v1", "position", 30)]),
    ("ferme la baie vitrée à 30%", [("v1", "position", 70)]),
    ("allume le lampadaire", [("l1", "on", None)]),
    ("allume la cuisine", [("s1", "on", None)]),
    ("règle le lampadaire à 80", [("l1", "brightness", 80)]),
    ("baisse le lampadaire", [("l1", "brightness", 35)]),
    ("allume la prise cafetière", [("s2", "on", None)]),
    ("arrête la cafetière", [("s2", "off", None)]),
    ("éteins tout", [("l1", "off", None), ("l2", "off", None), ("s1", "off", None), ("s2", "off", None), ("s3", "off", None)]),
    ("ouvre tout", [("v1", "open", None), ("v2", "open", None), ("v3", "open", None)]),
    ("ferme les volets du salon et allume le plafonnier",
     [("l2", "on", None), ("v1", "close", None), ("v2", "close", None)]),
    ("allume le lampadaire et le plafonnier", [("l1", "on", None), ("l2", "on", None)]),
    ("mets la baie vitrée et le volet fenêtre à 20 %", [("v1", "position", 20), ("v2", "position", 20)]),
    ("mets la baie vitrée en position favorite", [("v1", "my", None)]),
])
def test_voice_commands(text, expected):
    got, r = ids(text)
    assert got == expected, r.reply


@pytest.mark.parametrize("text", [
    "n'ouvre pas les volets", "ouvre le volet du grenier", "bonjour", "", "ouvre le volet du salon",
    "allume", "mets le volet de la chambre à 50 %", "ouvre",
])
def test_voice_does_nothing_when_unsure(text):
    got, r = ids(text)
    assert got == [] and not r.ok and r.reply


def test_voice_gate_needs_confirmation():
    got, r = ids("ouvre le portail")
    assert got == [("g1", "open", None)] and r.confirm
    relay = [{**next(d for d in HOUSE if d["id"] == "s2"), "name": "Portail", "kind": "gate"}]
    got, r = ids("ouvre le portail", relay)
    assert got == [("s2", "on", None)] and r.confirm
    assert ("g1", "stop", None) in ids("stop")[0]


def test_voice_scene_and_question():
    assert ids("lance le scénario bonne nuit")[1].scenes == ["nuit"]
    assert ids("bonne nuit")[1].scenes == ["nuit"]
    assert "19,5 degrés" in ids("quelle est la température de la chambre")[1].reply
    assert "ouvert" in ids("est-ce que la baie vitrée est ouverte")[1].reply


def test_tahoma_mapping():
    def device(url, ui, commands, states):
        return {"deviceURL": url, "label": "X", "available": True, "enabled": True, "type": 1,
                "controllableName": "io:X", "placeOID": "p1", "uiClass": ui, "widget": "PositionableRollerShutter",
                "definition": {"commands": [{"commandName": c, "nparams": 0} for c in commands], "states": []},
                "states": states, "attributes": []}
    setup = converter.structure(json.loads(json.dumps({"gateways": [], "devices": [
        device("io://1/1", "RollerShutter", ["open", "close", "stop", "my", "setClosure"],
               [{"name": "core:ClosureState", "type": 1, "value": 30}])]})), Setup)
    d = setup.devices[0]
    n = normalize(d, {"p1": "Salon"})
    assert n["kind"] == "cover" and n["state"]["position"] == 70
    assert set(n["caps"]) == {"open", "close", "stop", "my", "position"}
    c = to_command(d.definition.commands, "position", 70)
    assert (str(c.name), c.parameters) == ("setClosure", [30])
    with pytest.raises(ProviderError):
        to_command(d.definition.commands, "on", None)


def test_box_resolver():
    assert asyncio.run(BoxResolver("192.168.1.9").resolve("gateway-x.local", 8443))[0]["host"] == "192.168.1.9"


def test_voice_numbered_rooms():
    """Noms relevés dans une vraie maison : un numéro n'est pas un pourcentage."""
    def vr(id, name, room):
        return {"id": id, "name": name, "room": room, "kind": "cover", "available": True, "group": id,
                "caps": ["open", "close", "stop", "position"], "state": {"position": 100}}
    house = [vr("a", "VR Cuisine", "Chambre"), vr("b", "VR Chambre 1", "Chambre"), vr("c", "VR Salon", "Salon")]
    assert ids("ferme le volet de la chambre 1", house)[0] == [("b", "close", None)]
    assert ids("ferme le volet roulant de la chambre", house)[0] == [("b", "close", None)]
    assert ids("mets le volet chambre 1 à 40 %", house)[0] == [("b", "position", 40)]
    assert ids("ferme le volet cuisine", house)[0] == [("a", "close", None)]
    assert ids("ferme le volet chambre 3", house)[0] == []
    assert len(ids("ferme les volets de la chambre", house)[0]) == 2
    assert ids("mets le volet du salon à quatre-vingt-dix pour cent", house)[0] == [("c", "position", 90)]


def real_house():
    def d(id, name, room, kind, **state):
        caps = ["open", "close", "stop", "my", "position"] if kind == "cover" else ["on", "off"]
        return {"id": id, "name": name, "room": room, "kind": kind, "available": True, "group": id, "caps": caps, "state": state}
    return [d("cuisine", "VR Cuisine", "Chambre", "cover", position=100), d("salon", "VR Salon", "Salon", "cover", position=50),
            d("lsalon", "Lumière Salon", "Salon", "light", on=False), d("lrepas", "Lumière Repas", "Salle à manger", "light", on=True),
            d("chambre", "VR Chambre 1", "Chambre", "cover", position=100), d("repas", "VR Repas", "Salle à manger", "cover", position=100),
            d("relais", "Relais Shelly EM", "", "switch", on=False)]


COVERS = ["chambre", "cuisine", "repas", "salon"]


@pytest.mark.parametrize("text,action,targets", [
    ("Louvre le volet de la cuisine", "open", ["cuisine"]), ("ouvert le volet cuisine", "open", ["cuisine"]),
    ("ouvrent les volets", "open", COVERS), ("ferment les volets", "close", COVERS),
    ("fermeture des volets", "close", COVERS), ("et teint la lumière du repas", "off", ["lrepas"]),
    ("ferme la maison", "close", COVERS), ("ok maison ferme les volets", "close", COVERS),
    ("ferme le véhère salon", "close", ["salon"]), ("ouvre la fenêtre de la cuisine", "open", ["cuisine"]),
    ("ferme les volets sauf le salon", "close", ["chambre", "cuisine", "repas"]),
    ("ferme les volets sauf la cuisine et allume la lumière du salon", None, None),
    ("mais le volet du salon à 50 %", "position", ["salon"]), ("ouvre un peu le volet du salon", "position", ["salon"]),
    ("lumière salon", "on", ["lsalon"]), ("lumière repas", "off", ["lrepas"]), ("fermet le volet cuisine", "close", ["cuisine"]),
])
def test_voice_tolerates_transcription(text, action, targets):
    r = voice.understand(text, real_house(), [])
    if action is None:
        assert sorted(c[:2] for c in r.commands) == [("chambre", "close"), ("lsalon", "on"), ("repas", "close"), ("salon", "close")]
        return
    assert sorted(c[0] for c in r.commands) == targets and {c[1] for c in r.commands} == {action}, r.reply


def test_voice_dialogue():
    house, scenes = real_house(), [{"id": "n", "name": "Nuit"}]
    def hear(*texts, context=""):
        return voice.hear(list(texts), context, house, scenes)
    assert hear("mode nuit").scenes == hear("active le mode nuit").scenes == ["n"]
    assert "Lequel" in hear("ferme le volet").reply
    assert hear("salon", context="ferme le volet").commands == [("salon", "close", None)]
    assert "Que dois-je faire" in hear("volet cuisine").reply
    assert hear("ouvre", context="volet cuisine").commands == [("cuisine", "open", None)]
    assert hear("lumière salon", context="éteins la lumière").commands == [("lsalon", "off", None)]
    assert hear("vert le violet", "ouvre le volet salon").commands == [("salon", "open", None)]
    assert hear("n'ouvre pas le volet salon", "ouvre le volet salon").commands == []
    assert hear("il fait beau aujourd'hui").commands == []


EM_STATUS = {
    "wifi_sta": {"connected": True, "rssi": -42}, "cloud": {"connected": True}, "uptime": 32001,
    "update": {"has_update": True, "new_version": "20230913-114150/v1.14.0-gcb84623"},
    "relays": [{"ison": False, "timer_remaining": 0, "overpower": False}],
    "emeters": [{"power": 704.41, "reactive": -111.51, "pf": -0.99, "voltage": 236.38, "is_valid": True,
                 "total": 2268794.7, "total_returned": 0.0},
                {"power": 140.33, "reactive": -96.52, "pf": -0.82, "voltage": 236.38, "is_valid": True,
                 "total": 357284.3, "total_returned": 0.0}]}
EM_SETTINGS = {"name": None, "fw": "20230503-102005/v1.13.0-g9aed950", "emeters": [{"name": None}, {"name": None}],
               "relays": [{"name": None, "auto_off": 18000.0, "auto_on": 0.0, "schedule": True,
                           "schedule_rules": ["2330-0123456-on"]}]}


def test_shelly_em_is_complete():
    relay, a, b = parse("34945473de04", "SHEM", True, EM_STATUS, EM_SETTINGS)
    assert relay["name"] == "Relais Shelly EM" and relay["id"] == "34945473de04/switch/0"
    assert relay["state"] == {"on": False, "auto_off": 18000.0, "max_amps": 2, "schedule": ["23h30 : marche, tous les jours"]}
    assert [a["name"], b["name"], a["kind"]] == ["Pince 1", "Pince 2", "meter"]
    assert a["state"] == {"power": 704.41, "reactive": -111.51, "voltage": 236.38, "pf": 0.99, "apparent": 713.18,
                          "current": 3.02, "energy": 2268794.7, "returned": 0.0}
    info = box_info("x", "SHEM", True, EM_STATUS, EM_SETTINGS)
    assert (info["model"], info["firmware"], info["update"], info["wifi"]) == ("Shelly EM", "1.13.0", "1.14.0", -42)


def test_energy(tmp_path):
    text = ("Date/time UTC,Active energy Wh (1),Returned energy Wh (1),Min V,Max V\n"
            "2026-12-27 23:00,10.0,0,1,1\n2026-12-27 23:10,5.0,0,1,1\n2026-12-28 12:00,100,0,1,1\n")
    hours = read_history(text)
    assert hours == {"2026-12-28T00": 15.0, "2026-12-28T13": 100.0}  # heure de Paris
    with pytest.raises(ProviderError):
        read_history("Another file transfer is in progress!")
    e = Energy(Db(str(tmp_path)), "h")
    now = datetime(2026, 12, 29, 9, 30, tzinfo=UTC).timestamp()
    e.merge("k", hours)
    e.observe("k", {"power": 50, "energy": 1000}, now - 20)
    e.observe("k", {"power": 60, "energy": 1002}, now)
    e.observe("k", {"power": 60, "energy": 9002}, now + 5000)  # trou : non attribué
    r = e.report("k", now)
    assert (r["today"], r["yesterday"], r["month"]) == (2, 115, 117)
    day = e.series("k", "day", "2026-12-29")
    assert day["bars"][10] == ["2026-12-29T10", 2] and day["bars"][9][1] is None and len(r["live"]) == 3
    e.merge_totals("k", "days", {"2026-12-28": 100, "2026-12-01": 40})  # le cloud complète, sans rien réduire
    e.merge_totals("k", "months", {"2025-02": 900, "2024-01": 0})
    month, year = e.series("k", "month", "2026-12"), e.series("k", "year", "2025")
    assert len(month["bars"]) == 31 and month["bars"][27][1] == 115 and month["total"] == 157
    assert year["total"] == 900 and year["first"] == "2025-02" and len(year["bars"]) == 12
    e.save()
    assert Energy(Db(str(tmp_path)), "h").report("k", now)["yesterday"] == 115


def test_shelly_cloud():
    calls = []

    def handler(req: httpx.Request):
        if req.url.path == "/device/all_status":
            return httpx.Response(200, json={"isok": True, "data": {"devices_status": {
                "abc123": {"switch:0": {"output": True, "apower": 12.34, "voltage": 230, "aenergy": {"total": 5}},
                           "switch:1": {"output": False}, "cloud": {"connected": True}, "code": "SNSW-102"}}}})
        body = json.loads(req.content)
        if req.url.path.endswith("/get"):
            return httpx.Response(200, json=[{"id": "abc123", "code": "SNSW-102", "online": 1, "settings": {
                "sys": {"device": {"name": "Cuisine"}}, "switch:0": {"name": "Évier"}}}])
        calls.append((req.url.path, body))
        return httpx.Response(200)

    async def go():
        p = ShellyCloud({"server": "x.shelly.cloud", "auth_key": "k"}, httpx.MockTransport(handler))
        await p.connect()
        await p.execute([("abc123/switch/1", "on", None)])
        await p.close()
        return p.devices()
    a, b = asyncio.run(go())
    assert a["name"] == "Évier" and a["state"]["on"] is True and a["state"]["power"] == 12.34
    assert b["name"] == "Cuisine sortie 2"
    assert calls == [("/v2/devices/api/set/switch", {"id": "abc123", "channel": 1, "on": True})]


def test_shelly_local_both_generations():
    seen = []

    def gen2(req):
        seen.append((req.url.path, req.content))
        return httpx.Response(200, text=json.dumps({
            "/shelly": {"mac": "AA11BB", "gen": 2, "app": "Plus2PM"},
            "/rpc/Shelly.GetConfig": {"sys": {"device": {"name": "Volet bureau"}}},
            "/rpc/Shelly.GetStatus": {"cover:0": {"state": "open", "current_pos": 80, "pos_control": True}},
        }.get(req.url.path)))

    def gen1(req):
        seen.append((req.url.path, req.url.query))
        return httpx.Response(200, json={
            "/shelly": {"mac": "CC22DD", "type": "SHSW-1"}, "/settings": {"name": "Lampe"},
            "/status": {"relays": [{"ison": False}], "meters": [{"power": 0, "total": 600}]},
        }.get(req.url.path, {}))

    async def go(handler, command):
        p = ShellyLocal({"host": "192.168.1.5"}, httpx.MockTransport(handler))
        await p.connect()
        await p.execute([command])
        await p.close()
        return p.devices()[0]
    d = asyncio.run(go(gen2, ("aa11bb/cover/0", "position", 40)))
    assert d["name"] == "Volet bureau" and d["state"]["position"] == 80
    assert seen[-1][0] == "/rpc/Cover.GoToPosition" and json.loads(seen[-1][1]) == {"id": 0, "pos": 40}
    d = asyncio.run(go(gen1, ("cc22dd/switch/0", "on", None)))
    assert d["name"] == "Lampe" and d["state"] == {"on": False, "power": 0, "energy": 10.0}
    assert seen[-1] == ("/relay/0", b"turn=on")


PW = "un long mot de passe"


def visitor(ip="1.2.3.4"):
    """Un navigateur de plus, sur la même application déjà démarrée."""
    c = TestClient(main.app, base_url="https://testserver", follow_redirects=False)
    c.headers.update({"X-Domotique": "1", "X-Forwarded-For": ip})
    return c


def sign_up(c, email="moi@exemple.fr", **more):
    return c.post("/api/register", json={"email": email, "password": PW, **more})


def test_login(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    with TestClient(main.app, base_url="https://testserver", follow_redirects=False) as c:
        for path in ("/api/state", "/api/me", "/api/history", "/app.js", "/index.html", "/API/state", "/inconnu"):
            assert c.get(path).status_code == 401, path
        assert c.get("/").headers["location"] == "/connexion"
        for path in ("/healthz", "/connexion", "/confidentialite", "/connexion.js", "/style.css"):
            assert c.get(path).status_code == 200
        c.headers.update({"X-Domotique": "1", "X-Forwarded-For": "1.2.3.4"})
        for path in ("command", "scene", "accounts", "programs", "place", "override", "voice", "invite", "network", "leave", "password", "logout"):
            assert c.post(f"/api/{path}", json={}).status_code == 401, path
        assert sign_up(c, "moi").status_code == 422
        assert c.post("/api/register", json={"email": "a@b.fr", "password": "court"}).status_code == 422
        r = sign_up(c, "Moi@Exemple.fr")
        cookie = r.headers["set-cookie"].lower()
        assert r.status_code == 201 and all(x in cookie for x in ("__host-maison=", "secure", "httponly", "samesite=lax", "path=/"))
        assert c.get("/").status_code == 200 and c.get("/api/me").json()["email"] == "moi@exemple.fr"
        token = c.cookies["__Host-maison"]
        assert token.encode() not in (tmp_path / "maison.db").read_bytes()
        main.auth.db.sql.execute("UPDATE sessions SET expires = expires - 172800")
        assert "set-cookie" in c.get("/api/state").headers and "set-cookie" not in c.get("/api/state").headers
        # Changer le mot de passe déconnecte les autres appareils, pas celui-ci
        other = visitor()
        assert other.post("/api/login", json={"email": "moi@exemple.fr", "password": PW}).status_code == 200
        assert c.post("/api/password", json={"current": "faux", "password": "encore un long"}).status_code == 400
        assert c.post("/api/password", json={"current": PW, "password": "encore un long"}).status_code == 200
        assert c.get("/api/state").status_code == 200 and other.get("/api/state").status_code == 401
        token = c.cookies["__Host-maison"]
        assert c.post("/api/logout").status_code == 200
        assert visitor().get("/api/state", headers={"Cookie": f"__Host-maison={token}"}).status_code == 401
        good, bad = ({"email": "moi@exemple.fr", "password": p} for p in ("encore un long", "faux"))
        for n in range(5):
            assert other.post("/api/login", json=bad, headers={"X-Forwarded-For": f"9.9.9.{n}, 1.2.3.4"}).status_code == 401
        assert other.post("/api/login", json=good).status_code == 429
        assert other.post("/api/login", json=good, headers={"X-Forwarded-For": "5.6.7.8"}).status_code == 200
        codes = [sign_up(visitor("7.7.7.7"), f"x{n}@b.fr").status_code for n in range(6)]
        assert codes == [201] * 5 + [429]


def test_homes_are_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    with TestClient(main.app, base_url="https://testserver") as a:
        a.headers.update({"X-Domotique": "1", "X-Forwarded-For": "1.1.1.1"})
        b, guest = visitor("2.2.2.2"), visitor("3.3.3.3")
        assert sign_up(a, "a@b.fr").status_code == 201 and sign_up(b, "b@b.fr").status_code == 201
        assert sign_up(visitor(), "A@b.fr").status_code == 409
        assert a.post("/api/accounts", json={"type": "demo"}).status_code == 201
        state = a.get("/api/state").json()
        device, account = state["devices"][0]["id"], state["accounts"][0]["id"]
        light = next(d["id"] for d in state["devices"] if d["kind"] == "light")
        program = a.post("/api/programs", json={"name": "Nuit", "steps": [{"device": light, "action": "off"}]}).json()["id"]
        # B ne doit rien voir ni commander chez A
        seen = b.get("/api/state").json()
        assert not (seen["devices"] or seen["accounts"] or seen["programs"] or seen["scenes"] or seen["weather"])
        assert b.get("/api/energy").json() in ({}, [])
        assert b.post("/api/command", json={"devices": [light], "action": "off"}).status_code in (400, 404)
        assert b.post("/api/scene", json={"id": f"prog:{program}"}).status_code in (400, 404)
        assert b.get(f"/api/history?id={device}&unit=day&at=2026-01-01").status_code == 404
        assert b.delete(f"/api/accounts/{account}").status_code == 404
        assert b.post(f"/api/accounts/{account}/reconnect").status_code == 404
        b.delete(f"/api/programs/{program}")
        assert b.post("/api/override", json={"device": device, "name": "x", "kind": "light"}).status_code == 404
        assert len(a.get("/api/state").json()["programs"]) == 1
        # Invitation : à usage unique, droits limités
        token = a.post("/api/invite").json()["token"]
        assert sign_up(guest, "g@b.fr", invitation="invente").status_code == 410
        assert sign_up(guest, "g@b.fr", invitation=token).status_code == 201
        assert sign_up(visitor("4.4.4.4"), "h@b.fr", invitation=token).status_code == 410
        assert len(guest.get("/api/state").json()["devices"]) == len(state["devices"])
        assert guest.post("/api/command", json={"devices": [light], "action": "off"}).status_code == 200
        assert guest.post("/api/invite").status_code == 403 and guest.delete(f"/api/accounts/{account}").status_code == 403
        assert guest.post("/api/network", json={"on": False, "allowed": []}).status_code == 403
        assert "members" not in guest.get("/api/me").json()
        member = a.get("/api/me").json()["members"][0]["id"]
        assert b.delete(f"/api/members/{member}").status_code == 404
        assert a.delete(f"/api/members/{member}").status_code == 200 and guest.get("/api/state").status_code == 401
        # Réseau limité : seulement pour cette maison, seulement les nouveaux appareils
        for bad in ("abc", "0.0.0.0/0", "::/0"):
            assert a.post("/api/network", json={"on": True, "allowed": [bad]}).status_code == 422
        assert a.post("/api/network", json={"on": True, "allowed": []}).status_code == 400
        assert a.post("/api/network", json={"on": True, "allowed": ["1.1.1.1", "2001:db8:1:2::5/64"]}).status_code == 200
        assert a.get("/api/state", headers={"X-Forwarded-For": "8.8.8.8"}).status_code == 200
        for ip, code in (("1.1.1.1", 200), ("2001:db8:1:2:a::1", 200), ("::ffff:1.1.1.1", 200), ("1.1.1.1, 8.8.8.8", 403), ("rien", 403)):
            assert visitor(ip).post("/api/login", json={"email": "a@b.fr", "password": PW}).status_code == code, ip
        assert visitor("8.8.8.8").post("/api/login", json={"email": "b@b.fr", "password": PW}).status_code == 200
        # Adresses locales refusées par défaut
        assert b.post("/api/accounts", json={"type": "shelly_local", "host": "172.17.0.1"}).status_code == 400
        # Mot de passe oublié
        uid, user = main.auth.find("b@b.fr")
        link = main.auth.make_link("reset", user["home"], 3600, uid)
        assert sign_up(visitor(), "z@b.fr", invitation=link).status_code == 410
        assert visitor().post("/api/reset", json={"token": link, "password": "tout nouveau mot"}).status_code == 200
        assert b.get("/api/state").status_code == 401 and visitor().post("/api/reset", json={"token": link, "password": "tout nouveau mot"}).status_code == 410
        # Suppression : la maison disparaît de la base
        home = main.auth.find("a@b.fr")[1]["home"]
        assert a.post("/api/leave", json={"current": "faux"}).status_code == 400
        assert a.post("/api/leave", json={"current": PW}).status_code == 200 and a.get("/api/state").status_code == 401
        assert home not in main.houses
        assert not [n for (n,) in main.auth.db.sql.execute("SELECT name FROM docs") if home in n]


def test_listening_from_afar():
    """Voix de synthèse disant « ok maison ferme le volet du salon », affaiblie, avec écho et souffle."""
    with wave.open(str(Path(__file__).parent / "ok_maison.wav")) as f:
        voice_ = np.frombuffer(f.readframes(f.getnframes()), "<i2").astype(float)
    rng, n = np.random.default_rng(1), 7200
    tail = rng.normal(0, 1, n) * np.exp(-6.9 * np.arange(n) / n)
    tail[:60] = 0
    tail *= np.sqrt(.3 / (tail ** 2).sum())
    tail[0] = 1
    far = np.convolve(voice_, tail)[:len(voice_)] * .05
    far += rng.normal(0, 1, len(far)) * np.sqrt((far ** 2).mean()) * .06
    house = (("cover", "VR Salon", ""), ("light", "Lumière Repas", ""))
    good = lambda t: "ferme" in t

    def hear(x, keyword="Ok Maison", awake=False, listener=None):
        listener = listener or ear.Listener(keyword, house)
        listener.start(awake)
        for i in range(0, len(x), 4000):
            r = listener.feed(x[i:i + 4000], i + 4000 >= len(x), good)
            if r["done"]:
                return r, (i + 4000) / 16000
    # L'ordre est rendu avant la fin de l'enregistrement, même si du bruit continue derrière.
    longer = np.concatenate([far, rng.normal(0, 1, 48000) * np.abs(far[-3000:]).mean()])
    r, at = hear(longer)
    assert r == {"done": True, "wake": True, "text": "ferme le volet du salon"} and at < len(far) / 16000 + .5
    assert not hear(far, "Bonjour Paris")[0]["wake"]
    # Le mot-clé seul, puis l'ordre après une pause.
    listener = ear.Listener("Ok Maison", house)
    alone = np.concatenate([voice_[:int(1.42 * 16000)], np.zeros(8000)])
    assert hear(alone, listener=listener)[0] == {"done": True, "wake": True, "text": ""}
    order = np.concatenate([np.zeros(4000), voice_[int(1.45 * 16000):]])
    assert "ferme" in hear(order, awake=True, listener=listener)[0]["text"]
    assert "ferme" not in hear(order)[0]["text"]  # sans mot-clé, rien
    # Sans mot-clé récent, une conversation ne doit pas devenir un ordre.
    said = lambda t: [{"word": w, "conf": 1.0} for w in t.split()]
    assert ear.certain(said("oui je confirme"), said("oui je confirme"))
    assert not ear.certain(said("la descends les stop le salon"), said("la raison est simple c'est bon"))
    assert not ear.certain([], [])
    for silence in (np.zeros(50), np.zeros(16000), rng.normal(0, 300, 48000)):
        assert not hear(silence)[0]["wake"]
    assert ear.unknown("Ok Maison") == [] and ear.unknown("Ok Zblurg") == ["zblurg"]
    assert voice.sure("lance le programme nuit", [], [{"id": "n", "name": "Nuit"}])
    assert not voice.sure("lance pour", [], [{"id": "j", "name": "Jour"}])


def test_listen_route(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    with TestClient(main.app, base_url="https://testserver") as c:
        c.headers["X-Domotique"] = "1"
        url = "/api/listen?keyword=ok+maison&id=abcdef12"
        assert c.post(url, content=b"").status_code == 401
        assert sign_up(c).status_code == 201
        assert c.post(url, content=bytes(4000)).json() == {"done": True, "wake": False, "text": ""}  # suite d'une phrase inconnue
        assert c.post(url + "&start=true", content=bytes(64000)).json() == {"done": False, "wake": False, "text": ""}
        assert c.post(url + "&end=true", content=b"\xff" * 4001).json()["done"]
        assert c.post(url, content=bytes(ear.LONGEST * 4 + 1)).status_code == 413
        assert c.post("/api/listen?keyword=ok&id=..", content=b"").status_code == 422
        assert c.get("/api/keyword?word=ok+maison").json() == {"unknown": []}


def test_encrypted_database(tmp_path, monkeypatch):
    # Reprise de la version à une seule maison, appareils connectés compris
    db = Db(str(tmp_path))
    db.write("config", {"accounts": [{"id": "a", "password": "tres-secret"}]})
    db.write("energie", {"k": {"hours": {}, "last": None}})
    db.write("network", {"on": True, "allowed": ["1.1.1.1"]})
    db.write("user", {"email": "moi@exemple.fr", **secret(PW)})
    db.open_session(mark("jeton"), time.time() + 99999, "")
    auth = Auth(db)
    user, _ = auth.check("jeton")
    assert user["email"] == "moi@exemple.fr" and user["owner"] and matches(user, PW)
    assert Store(db, user["home"]).accounts[0]["password"] == "tres-secret" and "k" in Energy(db, user["home"]).data
    assert auth.network(user["home"])["on"] and db.read("user") is None and db.read("config") is None
    assert Auth(Db(str(tmp_path))).homes() == {user["home"]}
    assert b"tres-secret" not in (tmp_path / "maison.db").read_bytes()
    assert all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in tmp_path.iterdir())
    (tmp_path / "maison.cle").rename(tmp_path / "ailleurs")
    with pytest.raises(RuntimeError):  # surtout ne pas créer une nouvelle clé
        Db(str(tmp_path))
    assert not (tmp_path / "maison.cle").exists()


def test_api(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    with TestClient(main.app, base_url="https://testserver") as c:
        c.headers["X-Domotique"] = "1"
        assert sign_up(c).status_code == 201
        del c.headers["X-Domotique"]
        assert c.post("/api/accounts", json={"type": "demo"}).status_code == 403
        c.headers["X-Domotique"] = "1"
        assert c.post("/api/accounts", json={"type": "demo"}).status_code == 201
        assert c.post("/api/accounts", json={"type": "demo"}).status_code == 409
        s = c.get("/api/state").json()
        gate = next(d["id"] for d in s["devices"] if d["name"] == "Portail")
        assert c.post("/api/voice", json={"texts": ["ouvre le portail"]}).json()["confirm"] is True
        assert c.post("/api/voice", json={"texts": ["ouvre le portail"], "confirmed": True}).json()["confirm"] is False
        assert c.post("/api/voice", json={"text": "ouvre le portail", "confirmed": False}).json()["confirm"] is True
        assert c.post("/api/voice", json={}).status_code == 422
        assert c.post("/api/command", json={"devices": [gate], "action": "on"}).status_code == 400
        assert c.post("/api/command", json={"devices": [gate], "action": "open", "value": 101}).status_code == 422
        for bad in ({"type": "shelly_cloud", "server": "evil.com", "auth_key": "k"},
                    {"type": "shelly_local", "host": "8.8.8.8"}, {"type": "shelly_local", "host": "127.0.0.1"}):
            assert c.post("/api/accounts", json=bad).status_code == 422
        o = {"device": gate, "name": "Entrée", "room": "Rue", "kind": "gate", "hidden": True}
        assert c.post("/api/override", json=o).status_code == 200
        assert any(d["name"] == "Entrée" and d["hidden"] for d in c.get("/api/state").json()["devices"])
        assert stat.S_IMODE((tmp_path / "maison.db").stat().st_mode) == 0o600
        assert c.delete(f"/api/accounts/{s['accounts'][0]['id']}").status_code == 200
        assert c.get("/api/state").json()["devices"] == []


def jwt(**claims):
    return "x." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".y"


def test_shelly_authorization(tmp_path, monkeypatch):
    assert server_of(jwt(user_api_url="https://shelly-9-eu.shelly.cloud")) == "shelly-9-eu.shelly.cloud"
    for bad in ("nimporte", jwt(user_api_url="https://evil.com"), jwt(user_api_url="https://evil.com/.shelly.cloud"), jwt()):
        with pytest.raises(ProviderError):
            server_of(bad)
    p = ShellyAccount({"server": "s.shelly.cloud", "code": "c"},
                      httpx.MockTransport(lambda r: httpx.Response(401, json={"isok": False, "errors": {"x": 1}})))
    with pytest.raises(AuthError):
        asyncio.run(p.connect())


def test_shelly_account_realtime():
    box, asked = "34945473de04", []

    async def go():
        async def auth(req):
            assert (await req.post())["code"] == "c"
            return web.json_response({"access_token": jwt(exp=9e9)})

        async def status(req):
            assert req.headers["Authorization"].startswith("Bearer x.")
            return web.json_response({"isok": True, "data": {"devices_status": {
                "z": {**EM_STATUS, "_dev_info": {"id": box, "gen": "G1", "code": "SHEM", "online": True}},
                "b": {"_dev_info": {"id": "XB1", "gen": "GBLE", "code": "BLE"}}}}})

        async def names(req):
            return web.json_response({"isok": True, "data": {"devices": {box: {"id": box, "name": "Tableau"}}}})

        async def sock(req):
            ws = web.WebSocketResponse()
            await ws.prepare(req)
            raw = str(int(box, 16))
            await ws.send_json({"event": "Shelly:StatusOnChange", "device": {"id": raw}, "status": {"uptime": 5}})
            async for m in ws:
                order = m.json()
                asked.append(order)
                slow = len(asked) > 1
                await ws.send_json({"event": "Shelly:CommandResponse", "trid": order["trid"], "deviceId": raw,
                                    "data": "DEVICE_TIMED_OUT_COMMAND" if slow else {"isok": True}})
                if not slow:
                    await ws.send_json({"event": "Shelly:StatusOnChange", "device": {"id": raw},
                                        "status": {"relays": [{"ison": True}]}})
            return ws
        server = web.Application()
        server.router.add_post("/oauth/auth", auth)
        server.router.add_post("/device/all_status", status)
        server.router.add_post("/interface/device/list", names)
        server.router.add_get("/shelly/wss/hk_sock", sock)
        runner = web.AppRunner(server)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]

        class Local(ShellyAccount):
            ws_scheme, ws_port, http_scheme = "ws", port, "http"
        p = Local({"type": "shelly_account", "server": f"127.0.0.1:{port}", "code": "c"})
        await p.connect()
        await asyncio.sleep(0.3)
        p._read()
        assert len(p.boxes()) == 1 and p.boxes()[0]["uptime"] == 5 and p.devices()[0]["name"] == "Relais Tableau"
        await p.execute([(f"{box}/switch/0", "on", None)])
        await asyncio.sleep(0.1)
        p._read()
        assert p.devices()[0]["state"]["on"] is True
        with pytest.raises(Unconfirmed):
            await p.execute([(f"{box}/switch/0", "off", None)])
        await p.close()
        await runner.cleanup()
    asyncio.run(go())
    assert asked[0]["deviceId"] == str(int(box, 16)) and asked[0]["data"] == {"cmd": "relay", "params": {"id": 0, "turn": "on"}}


def test_shelly_cloud_history(tmp_path):
    asked = []

    def handler(req):
        if req.url.path == "/oauth/auth":
            return httpx.Response(200, json={"access_token": jwt(exp=9e9)})
        q = dict(req.url.params)
        asked.append(q)
        assert req.method == "GET" and req.url.path == "/v2/statistics/power-consumption/em-1p"
        if q["date_from"] == "2024-02-01 00:00:00":  # deux tarifs le même jour
            rows = [{"datetime": "2024-02-03 00:00:00", "consumption": 10.5, "tariff_id": "1"},
                    {"datetime": "2024-02-03 00:00:00", "consumption": 4, "tariff_id": "2"},
                    {"datetime": "2024-02-04 00:00:00", "missing": True}]
        else:
            return httpx.Response(500, json={})
        return httpx.Response(200, json={"interval": "day", "history": rows})

    async def go():
        account = {"id": "a", "type": "shelly_account", "server": "s.shelly.cloud", "code": "c"}
        hub = Hub(Store(Db(str(tmp_path)), "h"), Energy(Db(str(tmp_path)), "h"))
        hub.links["a"] = Link(account, ShellyAccount(account, httpx.MockTransport(handler)))
        for _ in range(2):  # la seconde fois vient de la mémoire
            r = await hub.history("a:box/emeter/1", "month", "2024-02")
        assert r["bars"][2] == ["2024-02-03", 14.5] and r["bars"][3][1] is None and r["total"] == 14.5 and len(r["bars"]) == 29
        assert (await hub.history("a:box/emeter/1", "day", "2024-02-03"))["problem"]
        assert (await hub.history("a:box/switch/0", "day", "2024-02-03"))["problem"] is None
    asyncio.run(go())
    assert len(asked) == 2 and asked[0]["channel"] == "1" and asked[0]["date_to"] == "2024-02-29 23:59:59"


def test_hub_follows_slow_devices(tmp_path, monkeypatch):
    class Slow(Demo):
        fail = False

        async def execute(self, commands):
            raise ProviderError("hors ligne") if self.fail else Unconfirmed("lent")

    async def go():
        hub = Hub(Store(Db(str(tmp_path)), "h"), Energy(Db(str(tmp_path)), "h"))
        old, new = Slow({"id": "a", "type": "shelly_cloud"}), Slow({"id": "b", "type": "shelly_cloud"})
        hub.links["a"] = Link(old.config, old)
        hub.store.overrides["a:s2"] = {"name": "Ballon", "room": "", "kind": "switch", "hidden": False}
        hub.energy.merge("a:m1", {"2026-12-29T10": 5})
        get = lambda: next(d for d in hub.devices() if d["id"] == "a:s2")
        await hub.execute([("a:s2", "on", None)])  # pas d'erreur : on attend l'état
        assert get()["pending"] == "on"
        with pytest.raises(ProviderError, match="encore en cours"):
            await hub.execute([("a:s2", "off", None)])
        hub.pending["a:s2"]["until"] = 0
        monkeypatch.setattr("app.hub.time.monotonic", lambda: 5.0)
        assert get()["notice"] == "Commande non confirmée"
        next(d for d in old.devices() if d["id"] == "s2")["state"]["on"] = True
        assert "pending" not in get() and not hub.pending
        old.fail = True
        with pytest.raises(ProviderError, match="hors ligne"):
            await hub.execute([("a:s2", "off", None)])
        assert not hub.pending
        hub._watch_boots()
        hub.boots["a:demo-em"]["uptime"] = 99999
        hub._watch_boots()
        assert len(next(b for b in hub.boxes() if b["id"] == "a:demo-em")["reboots"]) == 1
        hub._adopt("b", new)
        assert hub.store.overrides["b:s2"]["name"] == "Ballon" and hub.energy.data["b:m1"]["hours"]
    asyncio.run(go())


def test_shutter_motion(tmp_path):
    m = Motion(Store(Db(str(tmp_path)), "h"))
    see = lambda now, changed=None, **state: m.observe("a:v", state, changed, now)
    assert see(0, position=100, moving=False) is None
    # Volet qui se tait jusqu'à l'arrivée : 30 s réelles, 20 s supposées.
    m.command("a:v", {"position": 100}, "close", None, 1000)
    assert see(1000, position=100, moving=False)["way"] == "close"
    see(1003, 1002, position=100, moving=True)
    half = see(1012, 1002, position=100, moving=True)
    assert half["at"] == 50 and half["aim"] == 3 and half["left"] == 9.4
    assert see(1031, 1002, position=100, moving=True)["at"] == 3  # il attend la confirmation
    assert see(1033, 1032, position=100, moving=False)["way"] is None
    assert see(1034, 1032, position=0, moving=False) is None and m.known["a:v"] == {"down": 30.0}
    # Arrêt en route : on garde l'estimation jusqu'à la vraie position, sans rien apprendre.
    m.command("a:v", {"position": 0}, "open", None, 2000)
    see(2002, 2001, position=0, moving=True)
    m.command("a:v", {"position": 0}, "stop", None, 2011)
    assert see(2013, 2012, position=0, moving=False)["at"] == 50
    assert see(2014, 2012, position=47, moving=False) is None and "up" not in m.known["a:v"]
    # Volet qui n'a pas obéi, puis trajet lancé par une télécommande.
    m.command("a:v", {"position": 47}, "close", None, 3000)
    assert see(3005, position=47, moving=False) and see(3013, position=47, moving=False) is None
    assert see(4000, 3999, position=47, moving=True, target=0)["way"] == "close"
    # Volet qui donne sa position en route.
    assert see(4002, 3999, position=30, moving=True, target=0)["at"] == 30
    assert see(4010, 4009, position=0, moving=False, target=0) is None
    m.command("a:v", {"position": 0}, "close", None, 5000)  # déjà fermé
    assert not m.runs


def test_programs(tmp_path):
    ran = []

    class House(Demo):
        async def execute(self, commands):
            ran.extend(commands)
            if self.config["id"] == "b":
                raise ProviderError("en panne.")

    async def go():
        hub = Hub(Store(Db(str(tmp_path)), "h"), Energy(Db(str(tmp_path)), "h"))
        for i in "ab":
            hub.links[i] = Link({"id": i, "type": "demo"}, House({"id": i, "type": "demo"}))
            hub.links[i].status = "ok"
        devices = {d["id"]: d for d in hub.devices()}
        cover = next(k for k, d in devices.items() if d["kind"] == "cover" and "position" in d["caps"])
        lamp = next(k for k, d in devices.items() if d["kind"] == "light" and k.startswith("b:"))
        gate = next(k for k, d in devices.items() if d["kind"] == "gate")
        off = "off" if devices[lamp]["state"]["on"] else "on"
        steps = [{"device": cover, "action": "position", "value": 50}, {"device": lamp, "action": off, "value": None}]
        new = {"id": "", "name": "Bonne nuit", "steps": steps, "time": "07:30", "days": [0, 1]}
        one = hub.save_program(dict(new))
        with pytest.raises(ProviderError, match="déjà ce nom"):
            hub.save_program({**new, "name": "bonne NUIT"})
        with pytest.raises(ProviderError):  # un portail ne s'ouvre jamais tout seul
            hub.save_program({**new, "name": "x", "steps": [{"device": gate, "action": "open", "value": None}]})
        assert [s["id"] for s in hub.scenes() if s["name"] == "Bonne nuit"] == [f"prog:{one}"]
        with pytest.raises(ProviderError, match="en panne"):  # l'autre compte est bien commandé
            await hub.run_scene(f"prog:{one}")
        assert (cover[2:], "position", 50) in ran and hub.programs()[0]["last"]["problem"]
        same = "on" if devices[lamp]["state"]["on"] else "off"
        hub.pending.clear()
        ran.clear()
        hub.save_program({**new, "id": one, "steps": [{"device": lamp, "action": same, "value": None}]})
        await hub.run_program(one)
        assert not ran and hub.programs()[0]["last"]["problem"] is None  # déjà dans le bon état

        def at(day, hour, minute, second=0):
            return datetime(2026, 12, day, hour - 1, minute, second, tzinfo=UTC).timestamp()  # heure de Paris
        assert hub.due(at(28, 7, 29, 58), at(28, 7, 30, 3)) == [one]  # lundi
        assert hub.due(at(28, 7, 30, 3), at(28, 7, 30, 8)) == []
        assert hub.due(at(30, 7, 29, 58), at(30, 7, 30, 3)) == []  # mercredi
        assert hub.due(at(28, 1, 0), at(28, 7, 33)) == [one] and hub.due(at(28, 1, 0), at(28, 9, 0)) == []
        assert Store(Db(str(tmp_path)), "h").programs[0]["name"] == "Bonne nuit"
        hub.delete_program(one)
        assert not hub.programs()
    asyncio.run(go())


def test_weather(tmp_path):
    def handler(req):
        if "geocoding" in req.url.host:
            return httpx.Response(200, json={"results": [{"name": "Lyon", "latitude": 45.74846, "longitude": 4.84671, "admin1": "Rhône-Alpes", "country": "France"}]})
        assert req.url.params["latitude"] == "45.75"
        return httpx.Response(200, json={
            "current": {"time": "2026-12-29T18:45", "temperature_2m": -3.24, "weather_code": 71},
            "hourly": {"time": ["2026-12-29T17:00", "2026-12-29T18:00", "2026-12-29T19:00"], "temperature_2m": [1, 2, 3]},
            "daily": {"time": ["2026-12-29"], "temperature_2m_max": [4.5]}})

    async def go():
        w = Weather(Store(Db(str(tmp_path)), "h"), httpx.MockTransport(handler))
        assert w.report() is None
        found = (await w.search("lyon"))[0]
        await w.choose({k: found[k] for k in ("name", "latitude", "longitude")})
        assert w.report() == {"place": "Lyon", "temperature": None, "read_at": None, "forecast": None}
        await w.read()
        r = w.report()
        assert r["temperature"] == -3.2 and r["forecast"]["now"]["code"] == 71 and r["forecast"]["now"]["wind"] is None
        assert [h["temperature"] for h in r["forecast"]["hours"]] == [2, 3]  # à partir de l'heure en cours
        assert r["forecast"]["days"][0]["max"] == 4.5 and r["forecast"]["days"][0]["uv"] is None
        w.read_at -= 8000
        assert w.report()["temperature"] is None  # trop ancien pour être affiché
    asyncio.run(go())
    outside = {"id": "meteo", "name": "Extérieur", "room": "", "kind": "sensor", "caps": [], "available": True, "state": {"temperature": 4.5}}
    for text in ("quelle est la température extérieure", "quelle température fait-il dehors"):
        assert "4,5" in voice.hear([text], "", [outside], []).reply, text


@pytest.fixture(autouse=True)
def no_tempo(monkeypatch):
    async def quiet(self):
        pass
    monkeypatch.setattr(tempo.Tempo, "run", quiet)


def test_tempo():
    down, asked = set(), []
    at = lambda text: datetime.fromisoformat(text).replace(tzinfo=TZ)
    chance = lambda day, b, w, r: {"date": day, "probabilite_bleu": b, "probabilite_blanc": w, "probabilite_rouge": r}

    def handler(r):
        asked.append(r.url.host)
        if r.url.host in down:
            return httpx.Response(503)
        if "rte" in r.url.host:
            return httpx.Response(200, json={"values": {"2026-12-30": "RED", "2026-12-31": "BLUE", "2026-12-30-fallback": "false", "2026-12-31-fallback": "true"}})
        if r.url.path.endswith("/stats"):
            return httpx.Response(200, json={"joursBleusRestants": 204, "joursBlancsRestants": 24, "joursRougesRestants": 16})
        if "couleur" in r.url.host:
            return httpx.Response(200, json={"dateJour": "2026-12-31", "codeJour": 0 if r.url.path.endswith("tomorrow") else 3})
        return httpx.Response(200, json={"predictions": [chance("2026-12-31", .2, .1, .7), chance("2027-01-01", .498, .502, 0), chance("2027-01-02", 5, 0, 0), {"date": "x"}, chance("2027-01-03", 1, None, 0)]})

    async def go():
        t = tempo.Tempo(httpx.MockTransport(handler))
        assert t.report() is None
        now = at("2026-12-30T10:00")
        await t.read(now)
        r = t.report(now)
        assert len(r["days"]) == 8 and r["left"] == {"bleu": 204, "blanc": 24, "rouge": 16}
        assert r["days"][0] == {"date": "2026-12-30", "official": True, "color": "rouge", "chances": None}
        assert r["days"][1] == {"date": "2026-12-31", "official": False, "color": "rouge", "chances": {"bleu": 20, "blanc": 10, "rouge": 70}}  # pas encore publiée
        assert r["days"][2]["color"] == "blanc" and r["days"][3]["color"] is None and r["days"][4]["color"] is None
        assert t.report(at("2026-12-31T05:59"))["days"][0]["date"] == "2026-12-30"  # la journée finit à 6 h
        asked.clear()
        await t.read(now)
        assert "www.calendrier-tempo.fr" not in asked  # pas plus d'une fois par heure
        down.add("www.services-rte.com")
        await t.read(at("2026-12-31T08:00"))
        assert t.official == {"2026-12-31": "rouge"}  # source de secours
        t.read_at["expected"] -= 3 * 86400
        assert t.report(at("2026-12-31T08:00"))["days"][1]["color"] is None  # trop vieux
    asyncio.run(go())


class FakeGoogle:
    """Google Drive en miniature : un dossier, un sous-dossier, trois photos."""

    def __init__(self):
        self.calls, self.dead, self.scope = [], False, photos.SCOPE

    def __call__(self, r):
        url, q = r.url, dict(r.url.params)
        self.calls.append((r.method, url.host, url.path, q, r.headers.get("authorization")))
        if url.path == "/token":
            form = dict(httpx.QueryParams(r.content.decode()))
            if form["client_secret"] != "s" * 12 or self.dead:
                return httpx.Response(400, json={"error": "invalid_grant" if self.dead else "invalid_client"})
            return httpx.Response(200, json={"access_token": "acces", "expires_in": 3600, "scope": self.scope,
                                             **({"refresh_token": "long"} if form["grant_type"] == "authorization_code" else {})})
        if url.path == "/revoke":
            return httpx.Response(200)
        assert r.headers["authorization"] == "Bearer acces"
        if url.path.endswith("/about"):
            return httpx.Response(200, json={"user": {"emailAddress": "moi@example.com"}})
        if url.host.endswith("googleusercontent.com"):
            return httpx.Response(200, content=b"petite " + url.path.encode(), headers={"content-type": "image/jpeg"})
        if url.path.endswith("/files/lourde1"):
            return httpx.Response(200, content=b"entiere", headers={"content-type": "image/png"})
        if url.path.endswith("/files/dossier1"):
            return httpx.Response(200, json={"id": "dossier1", "name": "Vacances", "mimeType": photos.FOLDER})
        if url.path.endswith("/files"):
            image = lambda i, **m: {"id": i, "mimeType": "image/jpeg", "size": "9", "thumbnailLink": f"https://lh3.googleusercontent.com/{i}=s220", **m}
            files = []
            if "'root' in parents" in q["q"] and "image/" not in q["q"]:
                files = [{"id": "dossier1", "name": "Vacances"}]
            elif "'dossier1' in parents" in q["q"]:
                if not q.get("pageToken"):
                    return httpx.Response(200, json={"nextPageToken": "p2", "files": [image("photo001"), {"id": "sous0001", "mimeType": photos.FOLDER}]})
                files = [image("lourde1", mimeType="image/png", thumbnailLink="https://ailleurs.example.com/x=s220"), image("texte001", mimeType="image/svg+xml", thumbnailLink=None)]
            elif "'sous0001' in parents" in q["q"]:
                files = [image("photo002")]
            return httpx.Response(200, json={"files": files})
        return httpx.Response(404, json={})


def test_google_photos(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main, "BACK", "https://testserver")
    fake = FakeGoogle()
    with TestClient(main.app, base_url="https://testserver", follow_redirects=False) as c:
        c.headers["X-Domotique"] = "1"
        assert c.get("/api/photos").status_code == 401 and c.get(photos.RETURN).status_code == 401
        sign_up(c)
        house = next(iter(main.houses.values()))
        house.photos.http = httpx.AsyncClient(transport=httpx.MockTransport(fake))
        assert c.get("/api/google").json() == {"ready": False, "back": "https://testserver"}
        assert c.post("/api/google/start").status_code == 400
        main.auth.db.write("google", {"id": "x.apps.googleusercontent.com", "secret": "s" * 12})
        assert c.post("/api/google/start", headers={"Origin": "https://ailleurs.example.com"}).status_code == 409

        def back(**more):
            url = httpx.URL(c.post("/api/google/start", headers={"Origin": "https://testserver"}).json()["url"])
            assert url.host == "accounts.google.com" and url.params["scope"] == photos.SCOPE and "s" * 12 not in str(url)
            return c.get(photos.RETURN, params={"state": url.params["state"], "code": "abc", **more}).headers["location"], url.params["state"]
        assert back(state="autre")[0].endswith("erreur")  # retour que personne n'a demandé
        assert back(error="access_denied")[0].endswith("erreur") and "annulée" in c.get("/api/google/problem").json()["detail"]
        fake.scope = "openid"
        assert back()[0].endswith("erreur") and "cochez" in c.get("/api/google/problem").json()["detail"]
        fake.scope = photos.SCOPE
        where, state = back()
        assert where.endswith("/google") and c.get("/api/google").json()["email"] == "moi@example.com"
        assert c.get(photos.RETURN, params={"state": state, "code": "abc"}).headers["location"].endswith("erreur")  # une seule fois
        assert c.get("/api/photos").status_code == 400  # pas encore de dossier
        assert c.get("/api/google/folders").json() == {"folders": [{"id": "dossier1", "name": "Vacances"}], "photos": 0}
        assert c.get("/api/google/folders?parent=x' or 'a").status_code == 422
        assert c.post("/api/google/folder", json={"id": "dossier1"}).json() == {"photos": 4}
        assert set(c.get("/api/photos").json()["photos"]) == {"photo001", "photo002", "lourde1", "texte001"}
        r = c.get("/api/photos/photo002?size=1280")
        assert r.content == b"petite /photo002=s1280" and r.headers["cache-control"] == "no-store" and r.headers["content-type"] == "image/jpeg"
        assert c.get("/api/photos/lourde1").content == b"entiere"  # lien étranger ignoré : le jeton n'y est pas envoyé
        assert not any("ailleurs" in host for _, host, *_ in fake.calls)
        assert c.get("/api/photos/texte001").status_code == 400 and c.get("/api/photos/inconnue").status_code == 400
        assert c.get("/api/photos/photo001?size=99999").status_code == 422
        assert "long" not in c.get("/api/google").text + c.get("/api/state").text
        fake.dead, house.photos.until = True, 0
        assert c.get("/api/photos/photo001").status_code == 400 and c.get("/api/google").json()["broken"] is True
        assert c.request("DELETE", "/api/google").status_code == 200 and "email" not in c.get("/api/google").json()
        assert any(path == "/revoke" for _, _, path, *_ in fake.calls)
