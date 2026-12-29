"""Dépannage : remplace le compte de connexion et lève la limitation par adresse IP."""
import getpass
import os
import re
import sys

from .auth import Auth
from .db import Db


def main() -> None:
    auth = Auth(Db(os.environ.get("DATA_DIR", "data")))
    if auth.email:
        print(f"Compte actuel : {auth.email}. Il sera remplacé et tous les appareils seront déconnectés.")
    email = input("E-mail : ").strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        sys.exit("Cet e-mail n'est pas valide. Rien n'a été changé.")
    password = getpass.getpass("Mot de passe (12 caractères au moins, rien ne s'affiche) : ")
    if not 12 <= len(password) <= 200:
        sys.exit("Il faut entre 12 et 200 caractères. Rien n'a été changé.")
    if getpass.getpass("Encore une fois : ") != password:
        sys.exit("Les deux mots de passe sont différents. Rien n'a été changé.")
    auth.set_user(email, password)
    auth.db.write("network", {"on": False, "allowed": auth.network["allowed"]})
    print("C'est fait. Vous pouvez vous connecter.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nAnnulé. Rien n'a été changé.")
