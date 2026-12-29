from .base import AuthError, ChoiceNeeded, Provider, ProviderError, Unconfirmed
from .demo import Demo
from .shelly import ShellyCloud, ShellyLocal
from .shelly_account import ShellyAccount, server_of
from .tahoma import Tahoma

TYPES = {"tahoma_cloud": Tahoma, "tahoma_local": Tahoma, "shelly_cloud": ShellyCloud, "shelly_account": ShellyAccount,
         "shelly_local": ShellyLocal, "demo": Demo}
