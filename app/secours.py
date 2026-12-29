"""Mot de passe oublié, pour l'administrateur du serveur : donne un lien valable une heure pour en choisir un nouveau.
Ne crée aucun compte. Lève aussi la limitation par adresse IP de la maison, qui pourrait être la cause du blocage."""
import os
import sys

from .auth import Auth
from .db import Db

if __name__ == "__main__":
    auth = Auth(Db(os.environ.get("DATA_DIR", "data")))
    uid, user = auth.find(input("E-mail du compte bloqué : "))
    if not user:
        sys.exit("Aucun compte avec cet e-mail.")
    auth.set_network(user["home"], False, auth.network(user["home"])["allowed"])
    token = auth.make_link("reset", user["home"], 3600, uid)
    print(f"Ouvrez ce lien dans l'heure :\n{os.environ.get('SITE', '')}/connexion#secours={token}")
