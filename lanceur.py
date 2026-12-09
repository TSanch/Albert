"""Lanceur d'Albert Chat : double-clic sur AlbertChat.exe pour démarrer l'application.

L'exe doit rester dans le dossier du projet, à côté de albert_chat.py et du dossier .venv.
Fermer la fenêtre noire arrête l'application.
"""
import os
import subprocess
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    dossier = Path(sys.executable).resolve().parent
else:
    dossier = Path(__file__).resolve().parent

python = dossier / ".venv" / "Scripts" / "python.exe"
script = dossier / "albert_chat.py"


def erreur(message):
    print(message)
    input("\nAppuie sur Entrée pour fermer.")
    sys.exit(1)


if not script.exists():
    erreur(f"albert_chat.py introuvable dans {dossier}.\nPlace AlbertChat.exe dans le dossier du projet.")
if not python.exists():
    erreur(f"Environnement Python introuvable ({python}).\n"
           "Crée-le puis installe les dépendances : pip install -r requirements.txt")

env = os.environ.copy()
if not env.get("ALBERT_API_KEY"):
    # Clé enregistrée avec setx mais pas encore visible (Windows pas redémarré, etc.)
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as cle:
            env["ALBERT_API_KEY"] = winreg.QueryValueEx(cle, "ALBERT_API_KEY")[0]
    except OSError:
        pass

print("Albert Chat démarre… le navigateur va s'ouvrir.")
print("Ferme cette fenêtre pour arrêter l'application.\n")
try:
    code = subprocess.call([str(python), "-m", "streamlit", "run", str(script)], cwd=dossier, env=env)
except KeyboardInterrupt:
    code = 0
if code:
    erreur(f"\nL'application s'est arrêtée avec le code {code}.")
