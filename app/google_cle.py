"""Pour l'administrateur du serveur : enregistre la clé Google (chiffrée) qui permet aux maisons de connecter leur Google Drive."""
import os
import re
import sys
from getpass import getpass

from .db import Db
from .photos import RETURN

if __name__ == "__main__":
    db = Db(os.environ.get("DATA_DIR", "data"))
    back = (os.environ.get("GOOGLE_BACK") or os.environ.get("SITE", "")).rstrip("/")
    print(f"Adresse de retour à déclarer chez Google :\n  {back}{RETURN}\n")
    key = input("ID client : ").strip()
    if not re.fullmatch(r"[\w-]+\.apps\.googleusercontent\.com", key):
        sys.exit("Un ID client se termine par .apps.googleusercontent.com. Rien n'a été enregistré.")
    code = getpass("Code secret du client (il ne s'affiche pas) : ").strip()
    if len(code) < 10:
        sys.exit("Code secret trop court. Rien n'a été enregistré.")
    db.write("google", {"id": key, "secret": code})
    print("Clé Google enregistrée. Rechargez la page Paramètres, puis touchez « Connecter ».")
