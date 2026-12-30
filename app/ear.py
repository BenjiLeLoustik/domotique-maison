"""Écoute à distance : nettoie un court enregistrement, y guette le mot-clé, puis transcrit l'ordre.

Le modèle (Vosk, français) tourne ici : le son ne va chez aucun service extérieur et n'est jamais enregistré.
À quelques mètres du micro, c'est le bruit de fond qui empêche de reconnaître la voix, pas le volume :
d'où le débruitage avant toute chose, et un premier passage qui ne connaît que le mot-clé."""
import difflib
import json
import os
import re
import threading
import time
from functools import lru_cache

import numpy as np

RATE = 16000
LONGEST = 12 * RATE  # échantillons
SILENCE = .45  # secondes sans mot : l'ordre est fini
_lock = threading.Lock()
_model = None

OPENING = "ouvre|ouvre moi|ferme|monte|baisse|descends|remonte|arrête|stop"
LIGHTING = "allume|éteins|allume moi|éteins moi|baisse|monte"
NUMBERS = "dix|vingt|trente|quarante|cinquante|soixante|soixante dix|quatre vingts|quatre vingt dix|cent"
GENERIC = {"vr", "volet", "volets", "roulant", "store", "lumière", "lumières", "lampe", "prise", "le", "la", "les", "du", "de"}
DIGITS = {"0": "zéro", "1": "un", "2": "deux", "3": "trois", "4": "quatre", "5": "cinq", "6": "six", "7": "sept", "8": "huit", "9": "neuf"}
# Phrases qui sonnent comme un mot-clé courant : elles doivent pouvoir gagner contre lui.
DECOYS = "ok|okay|ok mais on|ok mais|okay mais|ok la maison|la maison|maison|à la maison|saison|la saison|raison|la raison|mais non|mais on|dis|dis moi|hé|et|le|la|les|je|tu|on|il|un|de|est|pas|que|bien|bon|oui|non"

# « ok mais on » se prononce exactement comme « ok maison » : il n'a sa place que dans le guet sévère.
FEW_DECOYS = "ok|okay|maison|la maison|à la maison|saison|et|le|la"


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


class Cleaner:
    """Débruitage de Wiener au fil de l'eau : le bruit de chaque fréquence est estimé sur les instants calmes."""
    SIZE, HOP = 512, 128

    def __init__(self):
        self.window = np.hanning(self.SIZE + 1)[:-1]
        self.low = np.clip((np.arange(self.SIZE // 2 + 1) * RATE / self.SIZE - 60) / 60, 0, 1)  # sans les grondements
        self.noise = None
        self.start()

    def start(self) -> None:
        """Nouvelle prise de parole ; le bruit de la pièce déjà appris est conservé."""
        self.rest, self.tail = np.zeros(self.SIZE), np.zeros(self.SIZE)
        self.before = np.zeros(self.SIZE // 2 + 1)
        self.fresh = True
        self.level = self.gain = 0.0

    def feed(self, x: np.ndarray, even: bool = True) -> np.ndarray:
        x = np.concatenate([self.rest, x])
        count = (len(x) - self.SIZE) // self.HOP + 1
        if count <= 0:
            self.rest = x
            return np.zeros(0)
        self.rest = x[count * self.HOP:]
        spectrum = np.fft.rfft(np.lib.stride_tricks.sliding_window_view(x[:(count - 1) * self.HOP + self.SIZE], self.SIZE)[::self.HOP] * self.window)
        power = np.abs(spectrum) ** 2
        if self.fresh:  # le premier morceau contient la seconde qui précède la voix
            energy = power[:, 3:].sum(1)
            real = np.flatnonzero(energy > 0)
            if len(real) >= 8:
                calm = power[real[np.argsort(energy[real])[:max(8, len(real) * 2 // 5)]]].mean(0)
                self.noise = calm if self.noise is None else .3 * self.noise + .7 * calm
                self.fresh = False
        if self.noise is None:
            return np.zeros(count * self.HOP)
        gain, level = np.empty_like(power), self.noise[3:].sum()
        for k, p in enumerate(power):
            if p[3:].sum() < 1.6 * level:
                self.noise = .97 * self.noise + .03 * p
                level = self.noise[3:].sum()
            ratio = p / (1.5 * self.noise + 1e-9)
            prior = .92 * self.before + .08 * np.maximum(ratio - 1, 0)
            gain[k] = np.maximum(prior / (1 + prior), .1)
            self.before = gain[k] ** 2 * ratio
        frames = np.fft.irfft(spectrum * gain * self.low, self.SIZE) * self.window / 1.5
        out = np.zeros(count * self.HOP + self.SIZE)
        out[:self.SIZE] = self.tail
        for k, frame in enumerate(frames):
            out[k * self.HOP:k * self.HOP + self.SIZE] += frame
        self.tail = out[count * self.HOP:]
        out = out[:count * self.HOP]
        return self._even(out) if even else out

    def _even(self, x: np.ndarray) -> np.ndarray:
        """Même niveau de près comme de loin."""
        frames = np.sqrt((x[:len(x) // 128 * 128].reshape(-1, 128) ** 2).mean(1))
        loud = np.sort(frames)[-max(1, len(frames) // 5):].mean()
        quiet = 2 * np.sqrt(self.noise[3:].sum() * 2) / self.SIZE  # rien de plus fort que le bruit : ce n'est pas une voix
        self.level = max(loud, self.level * .9, quiet, 1)
        gain = 3000 / self.level
        out = x * np.linspace(min(self.gain or gain, gain), gain, len(x))  # une voix qui démarre ne doit pas saturer
        self.gain = gain
        return out


def clean(x: np.ndarray) -> np.ndarray:
    """La même chose sur une phrase entière : le bruit y est mieux connu."""
    c = Cleaner()
    out = c.feed(np.concatenate([x, np.zeros(Cleaner.SIZE)]), even=False)
    loud = np.sort(np.sqrt((out[:len(out) // 320 * 320].reshape(-1, 320) ** 2).mean(1))) if len(out) >= 320 else np.zeros(1)
    top = loud[-max(1, len(loud) // 5):].mean()
    return out * 3000 / top if top > 0 else out


class Decoder:
    """Reconnaissance au fil de l'eau : `words` contient à tout moment les mots entendus et leur instant."""

    def __init__(self, rules: str | None):
        from vosk import KaldiRecognizer
        self.r = KaldiRecognizer(model(), RATE, rules) if rules else KaldiRecognizer(model(), RATE)
        self.r.SetWords(True)
        self.r.SetPartialWords(True)
        self.sure, self.words = [], []

    def feed(self, data: bytes) -> list[dict]:
        if self.r.AcceptWaveform(data):  # une pause clôt un premier résultat : on garde tout
            self.sure += json.loads(self.r.Result()).get("result", [])
            self.words = self.sure
        else:
            self.words = self.sure + json.loads(self.r.PartialResult()).get("partial_result", [])
        return self.words

    def finish(self) -> list[dict]:
        self.words = self.sure = self.sure + json.loads(self.r.FinalResult()).get("result", [])
        return self.words


def decode(sound: np.ndarray, rules: str | None = None) -> list[dict]:
    d, data = Decoder(rules), np.clip(sound, -32768, 32767).astype(np.int16).tobytes()
    for i in range(0, len(data), 8000):
        d.feed(data[i:i + 8000])
    return d.finish()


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
    return bool(found) and same >= .88 and min(w["conf"] for w in found) >= .5


def phrase(found: list[dict]) -> tuple[list[dict], float | None]:
    """Mots jusqu'à la première vraie pause, et l'instant de cette pause : la télévision peut continuer derrière."""
    kept = []
    for w in found:
        if w["word"] == "[unk]" and w["end"] - w["start"] < SILENCE:
            continue
        if kept and (w["word"] == "[unk]" or w["start"] - kept[-1]["end"] >= SILENCE):
            return kept, kept[-1]["end"]
        if w["word"] != "[unk]":
            kept.append(w)
    return kept, None


def solid(said: list[dict], level: float) -> bool:
    return bool(said) and sum(w["conf"] for w in said) / len(said) >= level


class Listener:
    """Écoute une prise de parole morceau par morceau et répond dès que l'ordre est complet.

    Le mot-clé suivi d'un ordre compris suffit. Suivi d'autre chose, un guet plus sévère doit le confirmer :
    une conversation ordinaire ne réveille donc pas la maison."""

    def __init__(self, keyword: str, house: tuple):
        self.keyword, self.house = keyword, house
        self.cleaner = Cleaner()
        self.busy = False
        self.called = -99.0  # dernière fois que le mot-clé a été dit seul
        self.start(False)

    def start(self, awake: bool) -> None:
        self.cleaner.start()
        self.awake, self.trusted = awake, awake and time.monotonic() - self.called < 5
        self.time, self.before, self.sound = 0.0, (None, ""), []
        self.wake = Decoder(wake_grammar(self.keyword, False))
        self.order = Decoder(order_grammar(self.house, self.keyword))
        self.free = Decoder(None) if awake and not self.trusted else None

    def _split(self, wake: list[dict], found: list[dict]) -> tuple[float | None, bool, list[dict], float | None]:
        """Fin du mot-clé, est-il sûr, mots de l'ordre, pause qui les suit."""
        at, own = find(wake, self.keyword), find(found, self.keyword)
        if at is None and own is None:
            return None, False, *(phrase(found) if self.awake else ([], None))
        limit = own - .01 if own is not None else at - .25
        return at if at is not None else own, at is not None, *phrase([w for w in found if w["start"] >= limit])

    def feed(self, sound: np.ndarray, end: bool, understood) -> dict:
        """`end` : la personne s'est tue. `understood(texte)` : est-ce un ordre valable ?"""
        self.sound.append(sound)
        clear = self.cleaner.feed(sound)
        if end:
            clear = np.concatenate([clear, np.zeros(RATE // 4)])
        self.time += len(clear) / RATE
        data = np.clip(clear, -32768, 32767).astype(np.int16).tobytes()
        for d in (self.wake, self.order, self.free):
            if d:
                d.feed(data)
                if end:
                    d.finish()
        at, heard, said, pause = self._split(self.wake.words, self.order.words)
        words, now = text(said), (None if at is None else round(at), text(said))
        settled = words and now == self.before and (pause is not None or self.time - said[-1]["end"] >= SILENCE)
        self.before = now
        if words and (settled or end) and (len(said) > 1 or self.awake and at is None) and self._valid(at, said, understood):
            return self._answer(at is not None or self.trusted, words)
        if not end:
            # Longtemps sans mot-clé (télévision) : on repart à neuf dans un creux.
            found = self.order.words
            if at is None and (self.time > 20 or self.time > 10 and (not found or self.time - found[-1]["end"] > .3)):
                self.start(self.awake)
            return {"done": False, "wake": heard, "text": ""}
        # Pas d'ordre compris : seconde lecture, avec toute la phrase pour juger du bruit.
        whole = np.concatenate(self.sound)[-LONGEST:]
        whole = clean(whole)
        if whole.any():
            at2, heard2, said2, _ = self._split(decode(whole, wake_grammar(self.keyword, False)), decode(whole, order_grammar(self.house, self.keyword)))
            confirmed = (heard or heard2) and find(decode(whole, wake_grammar(self.keyword, True)), self.keyword) is not None
            # Un mot seul (« nuit ») se glisse facilement dans une conversation : il faut un mot-clé confirmé.
            if self._valid(at2, said2, understood) and (len(said2) > 1 or confirmed and solid(said2, .9)):
                return self._answer(at2 is not None or self.trusted, text(said2))
            if heard and not words or confirmed:
                clear = words if said and min(w["conf"] for w in said) >= .8 and len(said) > 1 else ""
                return self._answer(True, clear)  # sans ordre clair, l'application demandera de répéter
        return {"done": True, "wake": False, "text": ""}

    def _valid(self, at: float | None, said: list[dict], understood) -> bool:
        if at is None and not self.awake or not said or not understood(text(said)):
            return False
        if at is not None or self.trusted:
            return solid(said, .7)
        return certain(said, phrase(self.free.words)[0])

    def _answer(self, wake: bool, words: str) -> dict:
        self.called = time.monotonic() if wake and not words else -99.0
        return {"done": True, "wake": wake, "text": words}
