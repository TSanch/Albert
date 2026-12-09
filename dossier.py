"""
Travail dans un dossier (comme Claude Code) : l'IA explore, lit et cherche librement dans le dossier ouvert ;
les modifications de fichiers et les commandes sont des propositions que l'utilisateur valide (sauf si les
modifications automatiques sont activées ; les commandes demandent toujours une validation).

Toutes les opérations restent dans le dossier ouvert. Avant chaque écriture, le fichier d'origine est
sauvegardé pour pouvoir annuler.
"""

import datetime as dt
import difflib
import fnmatch
import os
import re
import shutil
import subprocess
from pathlib import Path

IGNORES = {".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules", "__pycache__", ".idea", ".vscode",
           ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build", ".tox", ".next", "target"}
MAX_LIGNES_LUES = 2000
MAX_CARS_LUS = 80000
MAX_OCTETS_TEXTE = 2 * 1024 * 1024
MAX_RESULTATS_RECHERCHE = 200
DELAI_COMMANDE = 300            # secondes
MAX_CARS_SORTIE = 20000


class HorsDossier(Exception):
    pass


class FichierSensible(Exception):
    pass


# Fichiers de secrets : jamais lus, cherchés ni modifiés (leur contenu partirait vers l'API)
SENSIBLES = [".env", ".env.*", "*.env", "*.pem", "*.key", "*.pfx", "*.p12", "*.ppk", "*.kdbx", "*.keystore", "*.jks",
             "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "credentials*", "secrets.*", "*.secret", ".netrc",
             ".pgpass", ".npmrc", ".pypirc", ".git-credentials"]


def sensible(p):
    nom = Path(p).name.lower()
    return any(fnmatch.fnmatch(nom, m) for m in SENSIBLES)


def verifier_non_sensible(p, chemin):
    if sensible(p):
        raise FichierSensible(f"« {chemin} » est un fichier de secrets (mots de passe, clés) : il n'est pas transmis")


def verifier_syntaxe(chemin, texte):
    """Erreur de syntaxe de la nouvelle version d'un fichier (Python, JSON, TOML, YAML), ou ""."""
    ext = Path(chemin).suffix.lower()
    try:
        if ext in (".py", ".pyw"):
            compile(texte, chemin, "exec")
        elif ext == ".json":
            import json
            json.loads(texte)
        elif ext == ".toml":
            import tomllib
            tomllib.loads(texte)
        elif ext in (".yml", ".yaml"):
            try:
                import yaml
            except ImportError:
                return ""
            yaml.safe_load(texte)
    except SyntaxError as e:
        return f"ligne {e.lineno} : {e.msg}"
    except Exception as e:
        return str(e).split("\n")[0][:200]
    return ""


# ---------------------------------------------------------------------------
# Niveau de risque d'une commande
# ---------------------------------------------------------------------------
DANGERS = [
    (r"\b(Remove-Item|rm|del|erase|rd|rmdir|ri|Clear-Content)\b", "supprime des fichiers"),
    (r"\b(Move-Item|mv|move|Rename-Item|ren)\b", "déplace ou renomme des fichiers"),
    (r"\b(Set-Content|Out-File|Add-Content|New-Item|Copy-Item|cp|copy|xcopy|robocopy)\b|(^|[^-])\d?>{1,2}(?!&)\s*\S",
     "écrit des fichiers"),
    (r"\bformat(-volume)?\b|\bdiskpart\b", "formate un disque"),
    (r"Set-ExecutionPolicy|\breg(\.exe)?\s+(add|delete|import|copy)|HK(LM|CU|CR|U):|\bNew-ItemProperty|Set-ItemProperty",
     "modifie le registre ou la sécurité de Windows"),
    (r"\b(Stop-Process|kill|taskkill|Stop-Service|sc(\.exe)?\s+(stop|delete|config))\b", "arrête des programmes ou services"),
    (r"\b(shutdown|Restart-Computer|Stop-Computer|logoff)\b", "éteint ou redémarre le PC"),
    (r"\b(Invoke-WebRequest|iwr|Invoke-RestMethod|irm|curl|wget|Start-BitsTransfer|Net\.WebClient|ftp|scp|ssh)\b",
     "communique avec internet"),
    (r"\b(Start-Process|saps|start|runas|Invoke-Item|ii)\b", "lance un autre programme"),
    (r"\b(iex|Invoke-Expression)\b|-enc(odedcommand)?\b|FromBase64String", "exécute du code caché ou généré"),
    (r"\bgit\s+(push|reset\s+--hard|clean|checkout\s+--|restore|rebase|branch\s+-D|stash\s+drop)", "modifie l'historique git ou le dépôt distant"),
    (r"\b(pip|pip3|npm|winget|choco|scoop)\s+(install|uninstall|remove|i|add)\b", "installe ou désinstalle des logiciels"),
    (r"\b(net\s+(user|localgroup|share)|icacls|takeown|attrib|cipher|bcdedit|schtasks)\b", "modifie le système ou les droits"),
    (r"-Recurse\b.*-Force|-Force\b.*-Recurse", "agit récursivement et de force"),
]
LECTURE = re.compile(
    r"^\s*(git\s+(status|diff|log|show|branch|blame)\b[^;&>]*|(Get-ChildItem|gci|dir|ls|tree)\b[^;&>]*|"
    r"(Get-Content|gc|cat|type)\b[^;&>]*|Select-String\b[^;&>]*|(python|py)\s+(--version|-V)\s*|"
    r"pip\s+(list|show|freeze)\b[^;&>]*|(python|py)\s+-m\s+(py_compile|pyflakes|pip\s+(list|show))\b[^;&>]*|"
    r"Get-Location|pwd|Measure-Object\b[^;&>]*)"
    r"(\s*\|\s*(Select-String|Select-Object|select|Sort-Object|sort|Measure-Object|findstr|more|Format-Table|ft)\b[^;&>|]*)*\s*$",
    re.I)
TESTS = re.compile(r"^\s*((python|py)\s+-m\s+(pytest|unittest)\b[^;&>|]*|pytest\b[^;&>|]*|npm\s+(run\s+)?test\b[^;&>|]*)"
                   r"(\s*2>&1)?\s*$", re.I)
NIVEAUX = {"lecture": "lecture seule", "test": "tests", "normale": "modifie peut-être des fichiers du dossier",
           "dangereuse": "à risque"}


def risque_commande(commande, racine):
    """Renvoie (niveau, raisons) : niveau parmi lecture, test, normale, dangereuse."""
    raisons = [r for motif, r in DANGERS if re.search(motif, commande, re.I)]
    # Chemins hors du dossier de travail
    hors = []
    for chemin in re.findall(r"[A-Za-z]:\\[^\s'\";|,)]*|\\\\[^\s'\";|]+", commande):
        try:
            chemin_sur(racine, chemin)
        except HorsDossier:
            hors.append(chemin)
    if re.search(r"(^|[\s'\"(])\.\.[\\/]|(^|[\s'\"(])~[\\/]|\$env:|\$HOME|%[A-Z]+%", commande, re.I):
        hors.append("chemin relatif ou variable menant hors du dossier")
    if hors:
        raisons.append("vise des chemins hors du dossier de travail (" + ", ".join(hors[:3]) + ")")
    if raisons:
        return "dangereuse", raisons
    if LECTURE.match(commande):
        return "lecture", []
    if TESTS.match(commande):
        return "test", []
    return "normale", []


def chemin_sur(racine, chemin):
    """Chemin absolu dans le dossier ouvert ; refuse tout ce qui en sort (.., chemin absolu ailleurs, lien)."""
    racine = Path(racine).resolve()
    p = Path(chemin or ".")
    p = (p if p.is_absolute() else racine / p).resolve()
    if p != racine and racine not in p.parents:
        raise HorsDossier(f"« {chemin} » est en dehors du dossier de travail")
    return p


def relatif(racine, p):
    r = Path(p).resolve().relative_to(Path(racine).resolve()).as_posix()
    return r if r != "." else "."


def est_texte(p):
    try:
        with open(p, "rb") as f:
            debut = f.read(8192)
    except OSError:
        return False
    return b"\x00" not in debut


def lire_texte(p):
    data = Path(p).read_bytes()
    for codage in ("utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(codage), codage
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace"), "utf-8"


# ---------------------------------------------------------------------------
# Lecture (libre)
# ---------------------------------------------------------------------------
def arborescence(racine, chemin=".", profondeur=2, max_lignes=300):
    base = chemin_sur(racine, chemin)
    if not base.is_dir():
        return f"« {chemin} » n'est pas un dossier."
    lignes = []

    def parcourir(d, niveau):
        try:
            enfants = sorted(d.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except OSError:
            return
        for e in enfants:
            if len(lignes) >= max_lignes:
                return
            if e.name in IGNORES and e.is_dir():  # visible, mais sans son contenu (souvent énorme)
                lignes.append("  " * niveau + e.name + "/ (dossier technique : contenu non listé, "
                              "utilise arborescence avec ce chemin pour le voir)")
                continue
            if e.is_dir():
                lignes.append("  " * niveau + e.name + "/")
                if niveau + 1 < profondeur:
                    parcourir(e, niveau + 1)
            else:
                try:
                    taille = e.stat().st_size
                except OSError:
                    taille = 0
                lignes.append("  " * niveau + f"{e.name} ({taille // 1024 if taille >= 1024 else taille} "
                              f"{'Ko' if taille >= 1024 else 'o'})")
    parcourir(base, 0)
    if len(lignes) >= max_lignes:
        lignes.append("… (liste tronquée)")
    return f"{relatif(racine, base)}/\n" + "\n".join(lignes or ["(vide)"])


def lire(racine, chemin, debut=1, fin=None, lecteur=None):
    p = chemin_sur(racine, chemin)
    verifier_non_sensible(p, chemin)
    if not p.is_file():
        return f"« {chemin} » n'existe pas ou n'est pas un fichier."
    if not est_texte(p):
        if lecteur:  # PDF, Word, Excel… lus comme dans le chat
            return f"{relatif(racine, p)} (converti en texte) :\n" + (lecteur(p.name, p.read_bytes()) or "")[:MAX_CARS_LUS]
        return f"« {chemin} » est un fichier binaire."
    if p.stat().st_size > MAX_OCTETS_TEXTE:
        return f"« {chemin} » est trop gros ({p.stat().st_size // 1024} Ko) : lis-le par morceaux avec debut et fin."
    texte, _ = lire_texte(p)
    lignes = texte.splitlines()
    debut = max(1, int(debut or 1))
    fin = min(len(lignes), int(fin) if fin else debut + MAX_LIGNES_LUES - 1)
    morceau = "\n".join(f"{i:>5}  {lignes[i - 1]}" for i in range(debut, fin + 1))[:MAX_CARS_LUS]
    suite = f"\n… ({len(lignes) - fin} lignes de plus : relis avec debut={fin + 1})" if fin < len(lignes) else ""
    return f"{relatif(racine, p)} — lignes {debut} à {fin} sur {len(lignes)} :\n{morceau}{suite}"


def chercher(racine, motif, filtre="*", chemin="."):
    try:
        rx = re.compile(motif, re.I)
    except re.error:
        rx = re.compile(re.escape(motif), re.I)
    base = chemin_sur(racine, chemin)
    resultats, fichiers_vus = [], 0
    for dossier, sous, fichiers in os.walk(base):
        sous[:] = [s for s in sous if s not in IGNORES]
        for nom in fichiers:
            if not fnmatch.fnmatch(nom, filtre):
                continue
            p = Path(dossier) / nom
            if sensible(p):
                continue
            try:
                if p.stat().st_size > MAX_OCTETS_TEXTE or not est_texte(p):
                    continue
            except OSError:
                continue
            fichiers_vus += 1
            texte, _ = lire_texte(p)
            for n, ligne in enumerate(texte.splitlines(), 1):
                if rx.search(ligne):
                    resultats.append(f"{relatif(racine, p)}:{n}: {ligne.strip()[:200]}")
                    if len(resultats) >= MAX_RESULTATS_RECHERCHE:
                        return "\n".join(resultats) + "\n… (résultats tronqués)"
    return "\n".join(resultats) if resultats else f"Aucun résultat pour « {motif} » ({fichiers_vus} fichiers parcourus)."


# ---------------------------------------------------------------------------
# Écriture (proposée, puis appliquée)
# ---------------------------------------------------------------------------
def preparer_ecriture(racine, chemin, contenu):
    """Proposition d'écriture complète d'un fichier (création ou remplacement)."""
    p = chemin_sur(racine, chemin)
    verifier_non_sensible(p, chemin)
    if p.is_dir():
        raise ValueError(f"« {chemin} » est un dossier")
    ancien = lire_texte(p)[0] if p.is_file() else None
    return {"type": "fichier", "chemin": relatif(racine, p), "ancien": ancien, "nouveau": contenu}


def preparer_remplacement(racine, chemin, ancien_texte, nouveau_texte, tout=False, texte_base=None):
    """Proposition de remplacement d'un passage exact (qui doit être unique, sauf `tout`).
    `texte_base` : version du fichier à modifier si une proposition précédente n'est pas encore appliquée."""
    p = chemin_sur(racine, chemin)
    verifier_non_sensible(p, chemin)
    if texte_base is None and not p.is_file():
        raise ValueError(f"« {chemin} » n'existe pas (pour créer un fichier, utilise ecrire_fichier)")
    texte = texte_base if texte_base is not None else lire_texte(p)[0]
    if not ancien_texte:
        raise ValueError("le passage à remplacer est vide")
    n = texte.count(ancien_texte)
    if n == 0:
        # Tolère des fins de ligne Windows
        if texte.count(ancien_texte.replace("\n", "\r\n")):
            ancien_texte, nouveau_texte = ancien_texte.replace("\n", "\r\n"), nouveau_texte.replace("\n", "\r\n")
            n = texte.count(ancien_texte)
    if n == 0:
        raise ValueError("passage introuvable : relis le fichier et recopie le passage exactement (espaces compris)")
    if n > 1 and not tout:
        raise ValueError(f"passage présent {n} fois : ajoute des lignes autour pour qu'il soit unique")
    return {"type": "fichier", "chemin": relatif(racine, p), "ancien": texte,
            "nouveau": texte.replace(ancien_texte, nouveau_texte) if tout else texte.replace(ancien_texte, nouveau_texte, 1)}


def difference(action):
    ancien = (action.get("ancien") or "").splitlines(keepends=True)
    nouveau = (action.get("nouveau") or "").splitlines(keepends=True)
    d = "".join(difflib.unified_diff(ancien, nouveau, fromfile="avant/" + action["chemin"],
                                     tofile="après/" + action["chemin"], n=3))
    return d or "(aucun changement)"


def resume_difference(action):
    plus = moins = 0
    for ligne in difference(action).splitlines():
        if ligne.startswith("+") and not ligne.startswith("+++"):
            plus += 1
        elif ligne.startswith("-") and not ligne.startswith("---"):
            moins += 1
    return plus, moins


def appliquer(racine, action, dossier_sauvegardes):
    """Écrit le fichier ; garde l'original pour pouvoir annuler. Renvoie l'action mise à jour."""
    p = chemin_sur(racine, action["chemin"])
    actuel = lire_texte(p)[0] if p.is_file() else None
    if actuel != action.get("ancien"):
        raise ValueError("le fichier a changé depuis la proposition : redemande la modification à l'IA")
    sauvegarde = None
    if p.is_file():
        sauvegarde = Path(dossier_sauvegardes) / dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f") / action["chemin"]
        sauvegarde.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, sauvegarde)
        codage = lire_texte(p)[1]
    else:
        codage = "utf-8"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding=codage, newline="") as f:
        f.write(action["nouveau"])
    return dict(action, etat="appliquée", sauvegarde=str(sauvegarde) if sauvegarde else None)


def annuler(racine, action):
    p = chemin_sur(racine, action["chemin"])
    if action.get("sauvegarde") and Path(action["sauvegarde"]).is_file():
        shutil.copy2(action["sauvegarde"], p)
    elif action.get("ancien") is None and p.is_file():
        p.unlink()  # le fichier avait été créé : on le supprime
    return dict(action, etat="annulée")


# ---------------------------------------------------------------------------
# Commandes (toujours validées par l'utilisateur)
# ---------------------------------------------------------------------------
def executer(racine, commande, delai=DELAI_COMMANDE):
    """Lance la commande dans PowerShell, dans le dossier de travail. Renvoie (code, sortie)."""
    # Les deux flux sont déjà capturés ; « 2>&1 » ferait croire à PowerShell 5.1 qu'un programme qui écrit
    # sur la sortie d'erreur (unittest, pip…) a échoué.
    commande = re.sub(r"\s*2>&1\s*$", "", commande.strip())
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $OutputEncoding = [Text.Encoding]::UTF8; " + commande],
            cwd=str(Path(racine).resolve()), capture_output=True, timeout=delai,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), stdin=subprocess.DEVNULL)
        sortie = (r.stdout or b"").decode("utf-8", errors="replace") + (r.stderr or b"").decode("utf-8", errors="replace")
        code = r.returncode
    except subprocess.TimeoutExpired as e:
        sortie = ((e.stdout or b"").decode("utf-8", errors="replace") + f"\n(arrêtée au bout de {delai} s)")
        code = -1
    sortie = sortie.replace("\r\n", "\n").strip()
    if len(sortie) > MAX_CARS_SORTIE:
        sortie = sortie[:MAX_CARS_SORTIE // 2] + "\n… (sortie tronquée) …\n" + sortie[-MAX_CARS_SORTIE // 2:]
    return code, sortie


# ---------------------------------------------------------------------------
# Outils proposés au modèle
# ---------------------------------------------------------------------------
OUTILS = [
    {"type": "function", "function": {
        "name": "arborescence", "description": "Liste les fichiers et sous-dossiers (dossiers techniques ignorés).",
        "parameters": {"type": "object", "properties": {
            "chemin": {"type": "string", "description": "Relatif au dossier de travail (défaut « . »)."},
            "profondeur": {"type": "integer", "description": "1 à 4 (défaut 2)."}}}}},
    {"type": "function", "function": {
        "name": "lire_fichier", "description": "Lit un fichier, avec les numéros de ligne. Les PDF, Word, Excel… sont convertis en texte.",
        "parameters": {"type": "object", "properties": {
            "chemin": {"type": "string"}, "debut": {"type": "integer"}, "fin": {"type": "integer"}},
            "required": ["chemin"]}}},
    {"type": "function", "function": {
        "name": "chercher", "description": "Cherche une expression régulière dans les fichiers texte (insensible à la casse).",
        "parameters": {"type": "object", "properties": {
            "motif": {"type": "string"}, "filtre": {"type": "string", "description": "Ex. *.py (défaut : tous)."},
            "chemin": {"type": "string"}}, "required": ["motif"]}}},
    {"type": "function", "function": {
        "name": "remplacer",
        "description": "Modifie un fichier existant en remplaçant un passage exact (recopié depuis lire_fichier, sans "
                       "les numéros de ligne) par un nouveau. Le passage doit être unique : ajoute des lignes autour si besoin.",
        "parameters": {"type": "object", "properties": {
            "chemin": {"type": "string"}, "ancien": {"type": "string"}, "nouveau": {"type": "string"},
            "tout": {"type": "boolean", "description": "Remplacer toutes les occurrences."}},
            "required": ["chemin", "ancien", "nouveau"]}}},
    {"type": "function", "function": {
        "name": "ecrire_fichier", "description": "Crée un fichier, ou le réécrit entièrement (préfère remplacer pour une modification).",
        "parameters": {"type": "object", "properties": {"chemin": {"type": "string"}, "contenu": {"type": "string"}},
                       "required": ["chemin", "contenu"]}}},
    {"type": "function", "function": {
        "name": "proposer_commande",
        "description": "Propose une commande PowerShell à lancer dans le dossier (tests, script, installation…). Elle "
                       "n'est exécutée qu'après validation par l'utilisateur ; tu recevras alors sa sortie.",
        "parameters": {"type": "object", "properties": {
            "commande": {"type": "string"}, "raison": {"type": "string", "description": "Pourquoi, en une phrase."}},
            "required": ["commande"]}}},
]


def libelle(nom, args):
    c = args.get("chemin") or "."
    return {"arborescence": f"Arborescence de {c}", "lire_fichier": f"Lecture de {c}"
            + (f" (lignes {args.get('debut')}–{args.get('fin') or 'fin'})" if args.get("debut") else ""),
            "chercher": f"Recherche « {args.get('motif', '')} »" + (f" dans {args['filtre']}" if args.get("filtre") else ""),
            "remplacer": f"Modification de {c}", "ecrire_fichier": f"Écriture de {c}",
            "proposer_commande": f"Commande : {args.get('commande', '')}"}.get(nom, nom)
