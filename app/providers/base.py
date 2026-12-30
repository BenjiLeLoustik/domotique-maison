"""Contrat commun aux connecteurs.

Un appareil est un dict :
  id, name, room, kind, model, group, available, caps, state
kind   : cover | light | switch | gate | lock | sensor | meter
caps   : open close stop my position on off brightness lock unlock cycle
state  : position (0 fermé, 100 ouvert), on, brightness, power, energy, voltage,
         target (but du trajet en cours), favorite (position favorite),
         temperature, humidity, moving, locked, contact, motion, luminance
changed : facultatif, heure (epoch) du dernier démarrage ou arrêt du moteur
"""


class ProviderError(Exception):
    """Erreur à montrer telle quelle à l'utilisateur."""


class AuthError(ProviderError):
    """Identifiants refusés : ne pas réessayer en boucle."""


class Unconfirmed(ProviderError):
    """Commande envoyée sans réponse : elle a pu être exécutée, l'état suivant le dira."""


class ChoiceNeeded(ProviderError):
    """Le compte a plusieurs maisons, il faut en choisir une."""

    def __init__(self, choices: list[dict]):
        super().__init__("Plusieurs maisons sur ce compte : choisissez-en une.")
        self.choices = choices


class Provider:
    interval = 5.0

    def __init__(self, config: dict):
        self.config = config

    async def connect(self) -> None: ...
    async def poll(self) -> None: ...
    async def close(self) -> None: ...

    def devices(self) -> list[dict]:
        return []

    def scenes(self) -> list[dict]:
        return []

    def boxes(self) -> list[dict]:
        """Boîtiers physiques à détailler (Shelly)."""
        return []

    async def history(self) -> dict[str, dict[str, float]]:
        """Énergie par heure déjà enregistrée par les appareils : {id: {heure: Wh}}."""
        return {}

    async def period(self, native: str, unit: str, at: str) -> dict[str, float] | None:
        """Historique tenu par le cloud pour un jour, un mois ou une année ; None s'il n'y en a pas."""
        return None

    async def execute(self, commands: list[tuple[str, str, int | None]]) -> None:
        """commands : (id appareil, action, valeur)."""
        raise NotImplementedError

    async def run_scene(self, scene_id: str) -> None:
        raise ProviderError("Ce compte n'a pas de scénarios.")
