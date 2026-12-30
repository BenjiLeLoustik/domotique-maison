"""Compréhension des phrases en français. Aucune action ici : on renvoie ce qu'il faut faire."""
import difflib
import re
import unicodedata
from dataclasses import dataclass, field

VERBS = {
    "open": "ouvre ouverture ouvrent ouvrait ouvrir ouvrez ouvres leve lever levez releve monte monter montez remonte remonter deploie",
    "close": "ferme fermeture ferment fermait fermer fermez fermes baisse baisser baissez descend descends descendre abaisse replie",
    "stop": "stop stoppe stopper arrete arreter arretez",
    "on": "allume allumage allument allumer allumez allumes active activer branche demarre",
    "off": "eteins extinction eteignent eteint eteindre eteignez eteinds desactive coupe couper",
    "set": "mets met mettre mettez regle regler reglez positionne passe",
    "lock": "verrouille verrouiller",
    "unlock": "deverrouille deverrouiller",
    "scene": "lance lancer execute",
    "query": "quel quelle quels quelles etat combien est sont",
}
VERB = {w: v for v, ws in VERBS.items() for w in ws.split()}
# Transcriptions de même son que le navigateur écrit souvent à la place de l'ordre.
HOMOPHONES = [(re.compile(rf"\b(?:{a})\b"), b) for a, b in (
    (r"l ouvre|louvre|louvres|j ouvre|ouvre moi|ouvrez moi|ouvre les moi", "ouvre"),
    (r"et teins?t?|est teint|et tain|et thym|eteint moi|e teint", "eteins"),
    (r"a lume|ah lume|l allume|la lume|a l hume|allume moi|hallume", "allume"),
    (r"je ferme|ferme moi|ferme les moi|vers me|faire me", "ferme"),
    (r"(?:mais|met|mes|m est|m et)(?= (?:le|la|les|l|tous|tout) )", "mets"),
    (r"v r|vehere|v air|volets? roulants?", "volet"), (r"volee|volley|voler|volait|vole", "volet"),
)]
# Compris comme un ordre seulement s'il n'y a pas d'autre verbe : « ouvert le volet ».
PARTICIPLES = {"ouvert": "open", "ouverte": "open", "ouverts": "open", "ouvertes": "open", "fermee": "close",
               "fermees": "close", "allumee": "on", "allumees": "on", "eteinte": "off", "eteintes": "off"}
KIND_WORDS = {
    "volet": {"cover"}, "store": {"cover"}, "rideau": {"cover"}, "vr": {"cover"}, "persienne": {"cover"},
    "lumiere": {"light"}, "lampe": {"light"}, "eclairage": {"light"}, "spot": {"light"}, "ampoule": {"light"},
    "prise": {"switch"}, "interrupteur": {"switch"},
    "portail": {"gate"}, "serrure": {"lock"}, "porte": {"lock", "gate"},
}
ALL = {"tout", "tous", "toute", "toutes"}
STOPWORDS = set(
    "le la les l un une des du de d a au aux dans et puis en sur moi s il te vous plait stp svp ce cette ces mon ma "
    "mes pour cent pourcent pourcentage position ouverture maison appareil peux tu veux je voudrais que qu veuillez "
    "ok hey hop salut bonjour alors donc euh bon allez moi nous peu plus aussi encore "
    "maintenant merci dis bien vers jusqu avec y t elle ils elles ouvert ouverte ouverts ouvertes ferme fermee fermes "
    "fermees allume allumee allumes allumees eteint eteinte favorite niveau "
    "roulant roulants fait il degre degres temperature consommation c quoi".split())
NUMBERS = {"zero": 0, "dix": 10, "quinze": 15, "vingt": 20, "trente": 30, "quarante": 40, "cinquante": 50,
           "moitie": 50, "soixante": 60, "cent": 100}
DIGITS = {"deux": "2", "trois": "3", "quatre": "4", "cinq": "5"}
SENSITIVE = {"gate", "lock"}
WANTED = {"open": {"cover", "gate"}, "close": {"cover", "gate"}, "stop": {"cover", "gate"}, "my": {"cover"},
          "position": {"cover", "gate"}, "on": {"light", "switch"}, "off": {"light", "switch"},
          "brightness": {"light"}, "lock": {"lock"}, "unlock": {"lock"}}
SAID = {"open": "J'ouvre", "close": "Je ferme", "stop": "J'arrête", "on": "J'allume", "off": "J'éteins",
        "my": "Je mets en position favorite", "position": "Je règle", "brightness": "Je règle",
        "lock": "Je verrouille", "unlock": "Je déverrouille", "cycle": "J'actionne"}


@dataclass
class Result:
    reply: str
    commands: list[tuple[str, str, int | None]] = field(default_factory=list)
    scenes: list[str] = field(default_factory=list)
    confirm: bool = False
    ok: bool = True
    refused: bool = False  # « n'ouvre pas » : compris, et surtout ne rien tenter d'autre


class Misunderstood(Exception):
    pass


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower().replace("œ", "oe"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9%]+", " ", text.replace("%", " % ")).strip()


def stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word[-1] in "sx" else word


def words_of(text: str) -> set[str]:
    return {stem(w) for w in norm(text).split()} - STOPWORDS


def hear(texts: list[str], context: str, devices: list[dict], scenes: list[dict]) -> Result:
    """Essaie les transcriptions proposées par le navigateur, de la plus sûre à la moins sûre.
    `context` est la phrase restée incomplète : « ferme le volet » puis « salon »."""
    first = None
    for text in texts:
        tries = [text]
        if context and norm(text):
            joined = f"{context} {text}"
            has_verb = any(w in VERB for w in repair(text).split())
            tries = [text, joined] if has_verb else [joined, text]
        for attempt in tries:
            r = understand(attempt, devices, scenes)
            if r.ok or r.refused:
                return r
            first = first or r
    return first or Result("Je n'ai rien entendu.", ok=False)


def repair(text: str) -> str:
    phrase = norm(text)
    for pattern, right in HOMOPHONES:
        phrase = pattern.sub(right, phrase)
    # « [mets] les volets de la cuisine à 50 % » : le premier mot est souvent perdu.
    if re.search(r"%|pour ?cent", text) and not any(w in VERB for w in phrase.split()):
        phrase = f"mets {phrase}"
    return re.sub(r"\bdehors\b", "exterieur", phrase) if "temperature" in phrase else phrase


def understand(text: str, devices: list[dict], scenes: list[dict]) -> Result:
    phrase = repair(text)
    if not phrase:
        return Result("Je n'ai rien entendu.", ok=False)
    if {"pas", "jamais", "annule", "annuler"} & set(phrase.split()):
        return Result("D'accord, je ne fais rien.", ok=False, refused=True)
    if scene := find_scene(phrase, scenes):
        return Result(f"Je lance {scene['name']}.", scenes=[scene["id"]])
    try:
        parts = [one(p, devices) for p in split(find_verb(phrase, devices))]
    except Misunderstood as e:
        return Result(str(e), ok=False)
    commands = [c for p in parts for c in p.commands]
    return Result(" ".join(p.reply for p in parts), commands, confirm=any(p.confirm for p in parts))


def find_verb(phrase: str, devices: list[dict]) -> str:
    """Sans verbe connu, cherche un participe ou un verbe presque bien transcrit."""
    tokens = phrase.split()
    if any(t in VERB for t in tokens) or {"temperature", "consommation"} & set(tokens):
        return phrase
    standard = {"open": "ouvre", "close": "ferme", "on": "allume", "off": "eteins"}
    known = {w for d in devices for w in words_of(d["name"]) | words_of(d["room"])} | set(KIND_WORDS) | STOPWORDS
    for i, t in enumerate(tokens):
        if t in PARTICIPLES:
            tokens[i] = standard[PARTICIPLES[t]]
            return " ".join(tokens)
    for i, t in enumerate(tokens):
        if len(t) >= 5 and stem(t) not in known and t not in known:
            if close := difflib.get_close_matches(t, VERB, 1, 0.8):
                tokens[i] = close[0]
                return " ".join(tokens)
    return phrase


def split(phrase: str) -> list[str]:
    """« ferme le salon et la chambre et allume la cuisine » -> trois ordres.
    Un morceau sans verbe reprend le verbe précédent, et la valeur donnée une seule fois."""
    parts: list[str] = []
    group: list[str] = []  # morceaux qui partagent le même verbe

    def flush():
        value = next((v for v in map(find_value, map(str.split, group)) if v is not None), None)
        parts.extend(p if value is None or find_value(p.split()) else f"{p} a {value[0]}" for p in group)
        group.clear()

    verb = ""
    for piece in filter(str.strip, re.split(r"\b(?:et puis|et|puis)\b", phrase)):
        own = next((w for w in piece.split() if w in VERB), None)
        if own:
            flush()
            verb = own
            group.append(piece)
        else:
            group.append(f"{verb} {piece}")
    flush()
    return parts


def find_scene(phrase: str, scenes: list[dict]) -> dict | None:
    """« nuit », « mode nuit », « lance le scénario nuit »."""
    asked = bool(re.search(r"\b(scenarios?|programmes?|mode|lance|lancer|execute)\b", phrase))
    said = re.sub(r"\b(scenarios?|programmes?|mode|lance|lancer|execute|active|mets|passe|ok|en|le|la|l|s il (te|vous) plait)\b",
                  " ", phrase)
    names = {" ".join(re.sub(r"\b(le|la|l|en|mode|scenario|programme)\b", " ", norm(s["name"])).split()): s for s in scenes}
    said = " ".join(said.split())
    if said and said in names:
        return names[said]
    close = difflib.get_close_matches(said, [n for n in names if n], 1, 0.75) if asked else []
    return names[close[0]] if close else None


def find_value(tokens: list[str]) -> tuple[int, set[int]] | None:
    """Une valeur est toujours annoncée : « à 50 », « 50 % ». Sinon c'est un numéro : « chambre 1 »."""
    for i, t in enumerate(tokens):
        if not t.isdigit() and t not in NUMBERS or t == "cent" and i and tokens[i - 1] == "pour":
            continue
        used, value = {i}, int(t) if t.isdigit() else NUMBERS[t]
        if t == "vingt" and i and tokens[i - 1] == "quatre":
            used.add(i - 1)
            value = 80
        if not t.isdigit() and value >= 20 and value < 100 and i + 1 < len(tokens):
            if extra := {"cinq": 5, "dix": 10}.get(tokens[i + 1]):
                used.add(i + 1)
                value += extra
        before, after = min(used) - 1, max(used) + 1
        said = tokens[after:after + 1]
        if t == "moitie" or before >= 0 and tokens[before] in ("a", "sur") or said and said[0] in ("%", "pour", "pourcent"):
            return min(100, value), used
    return None


def one(phrase: str, devices: list[dict]) -> Result:
    phrase, _, exception = phrase.partition(" sauf ")
    if exception:
        words = {stem(w) for w in exception.split() if w not in STOPWORDS}
        spared = find(devices, words & set(KIND_WORDS), words - set(KIND_WORDS)) if words else []
        if not spared:
            raise Misunderstood(f"Je ne trouve pas « {exception} ».")
        devices = [d for d in devices if d not in spared]
    tokens = phrase.split()
    verbs = [(i, VERB[t]) for i, t in enumerate(tokens) if t in VERB]
    # « est-ce que le volet est ouvert », « quelle est la température » : une question.
    asking = bool(verbs) and verbs[0][1] == "query" or "temperature" in tokens or "consommation" in tokens
    verb = "query" if asking else (verbs[0][1] if verbs else None)
    if verb is None:
        return without_verb(tokens, devices)
    if verb == "scene":
        raise Misunderstood("Je ne trouve pas ce scénario.")

    value, spent = (None if asking else find_value(tokens)) or (None, set())
    used = {i for i, _ in verbs} | spent
    rest = [DIGITS.get(t, t) for i, t in enumerate(tokens) if i not in used and t != "%"]
    if "fenetre" in map(stem, rest) and not any("fenetre" in words_of(d["name"]) for d in devices):
        rest = ["volets" if t == "fenetres" else "volet" if t == "fenetre" else t for t in rest]
    if value is None and "peu" in rest and verb in ("open", "close"):
        value = 25
    everything = any(t in ALL for t in rest)
    kinds_said = [(t, stem(t)) for t in rest if stem(t) in KIND_WORDS]
    plural = everything or any(t != s for t, s in kinds_said) or "les" in rest
    kind_words = {s for _, s in kinds_said}
    content = {stem(t) for t in rest if t not in STOPWORDS and t not in ALL and stem(t) not in KIND_WORDS} - {"est"}

    if "maison" in rest and not content and not kind_words:
        everything = plural = True  # « ferme la maison »
    if asking:
        return answer(tokens, find(devices, kind_words, content))

    found = find(devices, kind_words, content)
    if content and not found:
        raise Misunderstood(f"Je ne trouve pas « {' '.join(t for t in rest if stem(t) in content)} ».")

    action = verb
    if verb == "stop" and found and content | kind_words and all(d["kind"] in ("light", "switch") for d in found):
        action = "off"  # « arrête la prise »
    lights = bool(kind_words) and all(KIND_WORDS[k] == {"light"} for k in kind_words) \
        or bool(found) and all(d["kind"] == "light" for d in found)
    if "favorite" in tokens:
        action, value = "my", None
    elif verb in ("open", "close", "set", "on") and value is not None:
        action = "brightness" if lights or verb == "on" else "position"
        if verb == "close" and action == "position":
            value = 100 - value
    elif verb in ("open", "close") and lights:  # « baisse la lumière »
        action, value = "brightness", None
    elif verb == "set":
        raise Misunderstood("À combien ? Dites par exemple « mets le volet du salon à 50 % ».")

    if action != "position" and action != "brightness":
        value = None
    able = [d for d in found if can(d, action)]
    if not kind_words:
        able = [d for d in able if d["kind"] in WANTED[action] or d["kind"] in SENSITIVE] or able
        if action in ("on", "off") and not everything and any(d["kind"] == "light" for d in able):
            named = [d for d in able if content and content <= words_of(d["name"])]
            able = named or [d for d in able if d["kind"] == "light"]  # « allume le salon »
    if not content and action != "stop" and not kind_words & {"portail", "serrure", "porte"}:
        able = [d for d in able if d["kind"] not in SENSITIVE]  # jamais emportés par « ouvre tout »
    if not able:
        if action in ("position", "brightness", "my") and found:
            raise Misunderstood("Cet appareil ne sait pas se régler à une position précise."
                                if action != "brightness" else "Cette lumière n'est pas variable.")
        raise Misunderstood("Je ne trouve pas d'appareil pour ça.")
    if not content and not kind_words and not everything and action != "stop" and len(able) > 1:
        raise Misunderstood("Quel appareil ?")
    if len(able) > 1 and not plural and content:  # le nom de l'appareil passe avant celui de la pièce
        able = [d for d in able if content <= words_of(d["name"])] or able
    if len(able) > 1 and not plural and kind_words:
        exact = [d for d in able if words_of(d["name"]) | words_of(d["room"]) == content | kind_words]
        if len(exact) != 1:
            raise Misunderstood("Lequel ? " + ", ".join(label(d) for d in able[:5]) + ".")
        able = exact

    online = [d for d in able if d["available"]]
    if not online:
        raise Misunderstood(f"{label(able[0])} ne répond pas." if len(able) == 1 else "Ces appareils ne répondent pas.")
    commands = []
    for d in online:
        level = value
        if action == "brightness" and level is None:
            step = 25 if verb == "open" else -25
            level = max(5, min(100, d["state"].get("brightness", 50) + step))
        commands.append((d["id"], real_action(d, action), level))
    names = ", ".join(label(d) for d in online) if len(online) <= 3 else f"{len(online)} appareils"
    suffix = f" à {commands[0][2]} %" if action in ("position", "brightness") else ""
    risky = action != "stop" and action != "lock" and any(d["kind"] in SENSITIVE for d in online)
    return Result(f"{SAID[action]} : {names}{suffix}.", commands, confirm=risky)


def without_verb(tokens: list[str], devices: list[dict]) -> Result:
    """« lumière salon » : on bascule. « volet cuisine » : on demande."""
    rest = [DIGITS.get(t, t) for t in tokens if t not in STOPWORDS and t not in ALL and t != "%"]
    kinds = {stem(t) for t in rest if stem(t) in KIND_WORDS}
    content = {stem(t) for t in rest} - kinds
    found = [d for d in find(devices, kinds, content) if d["caps"]] if kinds or content else []
    named = [d for d in found if content and content <= words_of(d["name"])] or found
    if len(named) == 1 and named[0]["kind"] == "light" and named[0]["state"].get("on") is not None:
        d = named[0]
        action = "off" if d["state"]["on"] else "on"
        return Result(f"{SAID[action]} : {label(d)}.", [(d["id"], action, None)])
    if named:
        raise Misunderstood("Que dois-je faire : " + ", ".join(label(d) for d in named[:3]) + " ?")
    raise Misunderstood("Je n'ai pas compris. Dites par exemple « ouvre les volets du salon ».")


def real_action(d: dict, action: str) -> str:
    """Un portail piloté par un simple contact ne connaît que « cycle » ou « on »."""
    if action in d["caps"]:
        return action
    if d["kind"] == "gate" and action in ("open", "close"):
        return "cycle" if "cycle" in d["caps"] else "on"
    return {"open": "unlock", "close": "lock"}.get(action, action)


def can(d: dict, action: str) -> bool:
    return real_action(d, action) in d["caps"]


def label(d: dict) -> str:
    return f"{d['name']} ({d['room']})" if d["room"] and not words_of(d["room"]) <= words_of(d["name"]) else d["name"]


def find(devices, kind_words: set[str], content: set[str]) -> list[dict]:
    out = []
    vocabulary = {w for d in devices for w in words_of(d["name"]) | words_of(d["room"])}
    # Tolère une petite erreur de transcription, sur les mots que la maison ne connaît pas.
    fixed = {w if w in vocabulary else next(iter(difflib.get_close_matches(w, vocabulary, 1, 0.8)), w)
             for w in content}
    for d in devices:
        own = words_of(d["name"]) | words_of(d["room"])
        if kind_words and not all(k in own or d["kind"] in KIND_WORDS[k] for k in kind_words):
            continue
        if fixed <= own:
            out.append(d)
    return out


def answer(tokens: list[str], found: list[dict]) -> Result:
    if "temperature" in tokens:
        found = [d for d in found if "temperature" in d["state"]]
    elif "consommation" in tokens:
        found = [d for d in found if "power" in d["state"]]
    said = [f"{label(d)} : {describe(d)}" for d in found[:6] if describe(d)]
    if not said:
        raise Misunderstood("Je n'ai pas cette information.")
    return Result(". ".join(said) + ".")


def describe(d: dict) -> str:
    s, out = d["state"], []
    if not d["available"]:
        return "hors ligne"
    if (p := s.get("position")) is not None:
        out.append("fermé" if p == 0 else "ouvert" if p == 100 else f"ouvert à {p} %")
    if "on" in s:
        out.append("allumé" if s["on"] else "éteint")
    if "locked" in s:
        out.append("verrouillé" if s["locked"] else "déverrouillé")
    if "temperature" in s:
        out.append(f"{s['temperature']:g} degrés".replace(".", ","))
    if "power" in s:
        out.append(f"{s['power']:g} watts".replace(".", ","))
    return ", ".join(out)


def sure(text: str, devices: list[dict], scenes: list[dict]) -> bool:
    """Ordre compris sans deviner : le nom d'un programme doit être dit en entier, pas seulement y ressembler."""
    r = hear([text], "", devices, scenes)
    said = norm(text).split()
    return r.ok and all(set(norm(s["name"]).split()) <= set(said) for s in scenes if s["id"] in r.scenes)
