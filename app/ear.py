"""Écoute à distance : nettoie un court enregistrement, y guette le mot-clé, puis transcrit l'ordre.

Le modèle (Vosk, français) tourne ici : le son ne va chez aucun service extérieur et n'est jamais enregistré.
À quelques mètres du micro, c'est le bruit de fond qui empêche de reconnaître la voix, pas le volume :
d'où le débruitage avant toute chose, et un premier passage qui ne connaît que le mot-clé."""
import difflib
import json
import os
import re
import threading
from functools import lru_cache

import numpy as np

RATE = 16000
LONGEST = 12 * RATE * 2  # octets
_lock = threading.Lock()
_model = None

OPENING = "ouvre|ouvre moi|ferme|monte|baisse|descends|remonte|arrête|stop"
LIGHTING = "allume|éteins|allume moi|éteins moi|baisse|monte"
NUMBERS = "dix|vingt|trente|quarante|cinquante|soixante|soixante dix|quatre vingts|quatre vingt dix|cent"
GENERIC = {"vr", "volet", "volets", "roulant", "store", "lumière", "lumières", "lampe", "prise", "le", "la", "les", "du", "de"}
DIGITS = {"0": "zéro", "1": "un", "2": "deux", "3": "trois", "4": "quatre", "5": "cinq", "6": "six", "7": "sept", "8": "huit", "9": "neuf"}
# Phrases qui sonnent comme un mot-clé courant : elles doivent pouvoir gagner contre lui.
DECOYS = "ok|okay|ok mais on|ok mais|okay mais|ok la maison|la maison|maison|à la maison|saison|la saison|raison|la raison|mais non|mais on|dis|dis moi|hé|et|le|la|les|je|tu|on|il|un|de|est|pas|que|bien|bon|oui|non"

FEW_DECOYS = "ok|okay|maison|la maison|à la maison|saison|ok mais on|et|le|la"


def model():
    global _model
    with _lock:
        if _model is None:
            from vosk import Model, SetLogLevel
            SetLogLevel(-2)
            _model = Model(os.environ.get("VOSK_MODEL", "/modele"))
        return _model


def words(text: str) -> list[str]:
    return re.findall(r"[a-zà-öø-ÿœæ]+|\d", text.lower())


@lru_cache(4096)
def known(word: str) -> bool:
    return model().vosk_model_find_word(word) >= 0


def spoken(text: str) -> str:
    """« VR Chambre 1 » -> « vr chambre un », sans les mots que le modèle ignore."""
    return " ".join(w for w in (DIGITS.get(w, w) for w in words(text)) if known(w))


def unknown(keyword: str) -> list[str]:
    return [w for w in words(keyword) if not known(DIGITS.get(w, w))]


def grammar(phrases) -> str:
    kept = dict.fromkeys(p for p in map(spoken, phrases) if p)
    return json.dumps([*kept, "[unk]"], ensure_ascii=False)


@lru_cache(64)
def wake_grammar(keyword: str, strict: bool) -> str:
    said = spoken(keyword)
    twins = {said, re.sub(r"\bok\b", "okay", said), re.sub(r"\bokay\b", "ok", said)}
    return grammar([*twins, *(d for d in (DECOYS if strict else FEW_DECOYS).split("|") if d not in twins)])


@lru_cache(64)
def order_grammar(house: tuple, keyword: str) -> str:
    """`house` : (type, nom, pièce) de chaque appareil, et ("scene", nom, ""). Les phrases données au modèle
    lui apprennent quels mots se suivent ; il peut quand même les combiner autrement."""
    def places(room):
        return [f"{link} {room}" for link in ("du", "de la", "des", "dans le", "dans la")] if room else []
    out = []
    kinds = {"cover": (OPENING, ("le volet", "les volets", "tous les volets", "le store")),
             "gate": (OPENING, ("le portail", "la porte", "le garage")),
             "light": (LIGHTING, ("la lumière", "les lumières", "toutes les lumières", "la lampe")),
             "switch": (LIGHTING, ("la prise", "le relais")),
             "lock": ("verrouille|déverrouille|ouvre|ferme", ("la porte", "la serrure"))}
    percents = [f"à {n} pour cent" for n in NUMBERS.split("|")]
    for kind, name, room in house:
        if kind == "scene":
            out += [f"{v} {name}" for v in ("lance", "lance le programme", "active", "mets")] + [name]
        elif kind in kinds:
            verbs, things = kinds[kind]
            targets = [name, *(f"{a} {name}" for a in ("le", "la"))]
            # « VR Salon » : la pièce est dans le nom, et on dira « le volet du salon ».
            where = " ".join(w for w in words(name) if w not in GENERIC)
            targets += [f"{t} {p}" for t in things for r in {room, where} for p in places(r)] + list(things)
            out += [f"{v} {t}" for v in verbs.split("|") for t in targets]
            if kind in ("cover", "light"):
                out += [f"mets {t} {p}" for t in targets for p in (*percents, "à moitié")]
    out += ["ouvre tout", "ferme tout", "éteins tout", "allume tout", "arrête tout", "tout ouvrir", "tout fermer", "tout éteindre",
            "quelle est la température", "quelle est la température dehors", "il fait combien dehors", "quelle est la consommation",
            "position favorite", "s'il te plaît", "et", "puis", "oui", "non", "annule", "oui je confirme", *percents]
    said, starts = spoken(keyword), {p.split()[0] for p in map(spoken, out) if p}
    return grammar([*out, *(f"{said} {w}" for w in sorted(starts))])


def clean(x: np.ndarray) -> np.ndarray:
    """Débruitage de Wiener : le bruit de chaque fréquence est estimé sur les instants les plus calmes."""
    size, hop = 512, 128
    window = np.hanning(size + 1)[:-1]
    x = np.concatenate([np.zeros(size), x, np.zeros(size + hop)])
    spectrum = np.fft.rfft(np.lib.stride_tricks.sliding_window_view(x, size)[::hop] * window)
    power = np.abs(spectrum) ** 2
    energy = power[:, 3:].sum(1)
    real = np.flatnonzero(energy > 0)
    if len(real) < 16:
        return np.zeros(len(x) - 2 * size - hop)
    noise = power[real[np.argsort(energy[real])[:max(8, len(real) // 5)]]].mean(0) * 1.5 + 1e-9
    gain, before = np.empty_like(power), np.zeros(power.shape[1])
    for k, p in enumerate(power / noise):
        prior = .92 * before + .08 * np.maximum(p - 1, 0)
        gain[k] = np.maximum(prior / (1 + prior), .1)
        before = gain[k] ** 2 * p
    gain *= np.clip((np.arange(power.shape[1]) * RATE / size - 60) / 60, 0, 1)  # sans les grondements
    frames = np.fft.irfft(spectrum * gain, size) * window
    out = np.zeros(len(x) + size)
    for k, frame in enumerate(frames):
        out[k * hop:k * hop + size] += frame
    out = out[size:len(x) - size - hop]
    loud = np.sort(np.sqrt((out[:len(out) // 320 * 320].reshape(-1, 320) ** 2).mean(1)))
    return out * 3000 / max(loud[-max(1, len(loud) // 5):].mean(), 1e-6)


def decode(sound: np.ndarray, rules: str | None = None) -> list[dict]:
    from vosk import KaldiRecognizer
    r = KaldiRecognizer(model(), RATE, rules) if rules else KaldiRecognizer(model(), RATE)
    r.SetWords(True)
    data, found = np.clip(sound, -32768, 32767).astype(np.int16).tobytes(), []
    for i in range(0, len(data), 8000):  # une longue pause clôt un premier résultat : on les garde tous
        if r.AcceptWaveform(data[i:i + 8000]):
            found += json.loads(r.Result()).get("result", [])
    return found + json.loads(r.FinalResult()).get("result", [])


def text(found: list[dict]) -> str:
    return " ".join(w["word"] for w in found if w["word"] != "[unk]")


def find(found: list[dict], keyword: str) -> float | None:
    """Instant où finit le mot-clé, ou None."""
    same = lambda w: "ok" if w == "okay" else w
    wanted, heard = [same(w) for w in spoken(keyword).split()], [same(w["word"]) for w in found]
    for i in range(len(heard) - len(wanted) + 1):
        if wanted and heard[i:i + len(wanted)] == wanted:
            return found[i + len(wanted) - 1]["end"]
    return None


def after(found: list[dict], keyword: str, end: float | None) -> str:
    """Ce qui suit le mot-clé : d'après les mots si on l'y retrouve, sinon d'après l'instant où il finit."""
    if end is None:
        return text(found)
    own = find(found, keyword)
    return text([w for w in found if w["start"] >= (own - .01 if own is not None else end - .25)])


def certain(found: list[dict], free: list[dict]) -> bool:
    """Le vocabulaire de la maison transforme n'importe quelle phrase en ordre. Sans mot-clé pour s'en assurer,
    la transcription libre doit dire à peu près la même chose : sinon c'était une conversation."""
    same = difflib.SequenceMatcher(None, text(found).replace(" ", ""), text(free).replace(" ", ""), False).ratio()
    return bool(found) and same >= .75 and min(w["conf"] for w in found) >= .5


def listen(pcm: bytes, keyword: str, house: tuple, awake: bool, understood) -> dict:
    """`awake` : on attend une réponse, le mot-clé n'est pas nécessaire. `understood(texte)` : est-ce un ordre valable ?

    Le premier guet est tolérant et entend le mot-clé de loin. S'il n'est pas suivi d'un ordre compris,
    un guet sévère doit confirmer : une conversation ordinaire ne réveille donc pas la maison."""
    sound = clean(np.frombuffer(pcm[:LONGEST // 2 * 2], dtype="<i2").astype(float))
    if not sound.any():
        return {"wake": False, "text": ""}
    end = find(decode(sound, wake_grammar(keyword, False)), keyword)
    if end is None and not awake:
        return {"wake": False, "text": ""}
    found = decode(sound, order_grammar(house, keyword))
    said = after(found, keyword, end)
    if end is None:
        return {"wake": False, "text": said if certain(found, decode(sound)) else ""}
    if said and understood(said):
        return {"wake": end is not None, "text": said}
    end = find(decode(sound, wake_grammar(keyword, True)), keyword)
    return {"wake": end is not None, "text": said if end is not None else ""}
