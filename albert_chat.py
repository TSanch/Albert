"""
Albert Chat v2 — interface locale pour les modèles d'Albert API (DINUM / Etalab).

Fonctions :
- choix automatique du modèle (ou manuel) ;
- conversations, images et documents enregistrés sur ton PC (SQLite) ;
- mémoire : profil + consignes permanentes, « souviens-toi que… » ;
- projets : consignes et base de documents interrogée automatiquement ;
- recherche web optionnelle (DuckDuckGo) avec sources ;
- recherche dans les anciennes conversations ;
- régénérer / modifier le dernier message, copier une réponse ;
- raisonnement du modèle affiché quand il est disponible ;
- dictée vocale ;
- export Markdown et Word.

Lancement :  streamlit run albert_chat.py
Clé API   :  variable d'environnement ALBERT_API_KEY
"""

import base64
import datetime as dt
import hashlib
import io
import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path

import numpy as np
import streamlit as st
from openai import OpenAI

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
BASE_URL = "https://albert.api.etalab.gouv.fr/v1"
DOSSIER = Path.home() / ".albert_chat"
DB_PATH = DOSSIER / "conversations.db"
FICHIERS = DOSSIER / "fichiers"
RESUMES = DOSSIER / "resumes"
RESUME_TOUS_LES = 10            # mise à jour du résumé tous les N nouveaux messages

MODELES = {
    "raisonnement": "deepseek-v4-flash-0731",        # modèle principal
    "vision": "gemma-4-31b-it",                       # images, figures
    "rapide": "ministral-3-8b-instruct-2512",         # tâches simples + routage
    "ocr": "openweight-ocr",                          # transcription d'images (alias Albert)
    "secours": "gpt-oss-120b",                        # si un modèle est indisponible
    "resume": "gpt-oss-120b",                         # résumés des conversations
    "embeddings": "openweight-embeddings",            # recherche dans les documents
}
# Modèles OCR acceptés par le chat, par ordre de préférence
CANDIDATS_OCR = ["openweight-ocr", "lightonocr-3-4b"]
# Alias publiés par l'API (alias -> identifiant), remplis au démarrage
ALIAS = {}
# Taille de contexte de chaque modèle en tokens (identifiant -> tokens), remplie au démarrage
CONTEXTES = {}
CONTEXTE_PAR_DEFAUT = 32768     # si l'API ne donne pas la taille
RESERVE_REPONSE = 8192          # tokens gardés libres pour la réponse
CARS_PAR_TOKEN = 3              # estimation prudente pour du français
TOKENS_PAR_IMAGE = 1500

MOTS_OCR = re.compile(r"transcri|ocr|num[ée]ris|retape|extrai[st]? le texte|recopie", re.I)
MOTS_MEMOIRE = re.compile(r"souviens[- ]toi|retiens (bien |que )|m[ée]morise|n'oublie pas que|rappelle[- ]toi que", re.I)
MOTS_WEB = re.compile(r"internet|en ligne|sur le web|\bweb\b|cherche|recherche|actualit|aujourd'hui|"
                      r"cette semaine|ce mois|r[ée]cent|derni[èe]re?s? (nouvelles|infos?|annonces?)|source", re.I)
MAX_PAGES_PDF = 30
TAILLE_MORCEAU = 1200
CHEVAUCHEMENT = 200
NB_EXTRAITS = 6

SYSTEM_PROMPT = (
    "Tu es un assistant utile, précis et honnête. Réponds en français sauf demande contraire. "
    "Utilise le Markdown pour structurer quand c'est utile. Si tu n'es pas sûr d'une information, dis-le. "
    "Quand tu utilises des extraits de documents ou de pages web fournis, cite la source entre crochets, ex. [2]."
)


# ---------------------------------------------------------------------------
# Stockage local (SQLite)
# ---------------------------------------------------------------------------
def _colonnes(con, table):
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


@st.cache_resource
def db():
    DOSSIER.mkdir(parents=True, exist_ok=True)
    FICHIERS.mkdir(parents=True, exist_ok=True)
    RESUMES.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS conversations (
        id INTEGER PRIMARY KEY AUTOINCREMENT, titre TEXT, cree REAL, modifie REAL);
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT, conv_id INTEGER,
        role TEXT, contenu TEXT, affichage TEXT, modele TEXT, raison TEXT, cree REAL);
    CREATE TABLE IF NOT EXISTS reglages (cle TEXT PRIMARY KEY, valeur TEXT);
    CREATE TABLE IF NOT EXISTS projets (
        id INTEGER PRIMARY KEY AUTOINCREMENT, nom TEXT, instructions TEXT, cree REAL);
    CREATE TABLE IF NOT EXISTS documents (
        id INTEGER PRIMARY KEY AUTOINCREMENT, projet_id INTEGER, nom TEXT, cree REAL);
    CREATE TABLE IF NOT EXISTS morceaux (
        id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER, projet_id INTEGER,
        texte TEXT, vecteur BLOB);
    """)
    # Mise à niveau d'une base créée par la version 1
    if "projet_id" not in _colonnes(con, "conversations"):
        con.execute("ALTER TABLE conversations ADD COLUMN projet_id INTEGER")
    for col in ("images", "raisonnement", "sources"):
        if col not in _colonnes(con, "messages"):
            con.execute(f"ALTER TABLE messages ADD COLUMN {col} TEXT")
    con.commit()
    return con


def reglage(con, cle, defaut=""):
    r = con.execute("SELECT valeur FROM reglages WHERE cle=?", (cle,)).fetchone()
    return r[0] if r else defaut


def set_reglage(con, cle, valeur):
    con.execute("INSERT OR REPLACE INTO reglages (cle, valeur) VALUES (?,?)", (cle, valeur))
    con.commit()


def nouvelle_conversation(con, projet_id=None, titre="Nouvelle conversation"):
    t = time.time()
    cur = con.execute("INSERT INTO conversations (titre, cree, modifie, projet_id) VALUES (?,?,?,?)",
                      (titre, t, t, projet_id))
    con.commit()
    return cur.lastrowid


def lister_conversations(con, projet_id, recherche=""):
    filtre_projet = "c.projet_id IS NULL" if projet_id is None else "c.projet_id = ?"
    params = [] if projet_id is None else [projet_id]
    if recherche:
        motif = f"%{recherche}%"
        return con.execute(f"""SELECT DISTINCT c.id, c.titre, c.modifie FROM conversations c
            LEFT JOIN messages m ON m.conv_id = c.id
            WHERE (c.titre LIKE ? OR m.affichage LIKE ?)
            ORDER BY c.modifie DESC""", (motif, motif)).fetchall()
    return con.execute(f"SELECT c.id, c.titre, c.modifie FROM conversations c WHERE {filtre_projet} "
                       "ORDER BY c.modifie DESC", params).fetchall()


def conversation(con, conv_id):
    return con.execute("SELECT id, titre, projet_id FROM conversations WHERE id=?", (conv_id,)).fetchone()


def charger_messages(con, conv_id):
    lignes = con.execute(
        "SELECT id, role, contenu, affichage, modele, raison, images, raisonnement, sources "
        "FROM messages WHERE conv_id=? ORDER BY id", (conv_id,)).fetchall()
    cles = ("id", "role", "contenu", "affichage", "modele", "raison", "images", "raisonnement", "sources")
    out = []
    for l in lignes:
        m = dict(zip(cles, l))
        m["images"] = json.loads(m["images"]) if m["images"] else []
        m["sources"] = json.loads(m["sources"]) if m["sources"] else []
        out.append(m)
    return out


def ajouter_message(con, conv_id, role, contenu, affichage=None, modele=None, raison=None,
                    images=None, raisonnement=None, sources=None):
    t = time.time()
    con.execute(
        "INSERT INTO messages (conv_id, role, contenu, affichage, modele, raison, cree, images, raisonnement, sources) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (conv_id, role, contenu, affichage or contenu, modele, raison, t,
         json.dumps(images or []), raisonnement, json.dumps(sources or [])))
    con.execute("UPDATE conversations SET modifie=? WHERE id=?", (t, conv_id))
    con.commit()


def supprimer_messages_depuis(con, message_id):
    m = con.execute("SELECT conv_id FROM messages WHERE id=?", (message_id,)).fetchone()
    if m:
        con.execute("DELETE FROM messages WHERE conv_id=? AND id>=?", (m[0], message_id))
        con.commit()
        # Le résumé décrivait des messages supprimés : il sera refait
        if lire_resume(m[0])[1] >= message_id:
            chemin_resume(m[0]).unlink(missing_ok=True)


def renommer(con, conv_id, titre):
    con.execute("UPDATE conversations SET titre=? WHERE id=?", (titre, conv_id))
    con.commit()


def supprimer_conversation(con, conv_id):
    con.execute("DELETE FROM messages WHERE conv_id=?", (conv_id,))
    con.execute("DELETE FROM conversations WHERE id=?", (conv_id,))
    con.commit()
    chemin_resume(conv_id).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Client Albert API
# ---------------------------------------------------------------------------
@st.cache_resource
def client_albert():
    cle = os.environ.get("ALBERT_API_KEY")
    return OpenAI(base_url=BASE_URL, api_key=cle) if cle else None


@st.cache_data(ttl=3600)
def catalogue(_client):
    """({id_modele: type}, {alias: id_modele}, {id_modele: contexte max en tokens})."""
    try:
        modeles = _client.models.list().data
    except Exception:
        return {}, {}, {}
    types = {m.id: getattr(m, "type", None) for m in modeles}
    alias = {a: m.id for m in modeles for a in (getattr(m, "aliases", None) or [])}
    contextes = {m.id: getattr(m, "max_context_length", None) for m in modeles
                 if getattr(m, "max_context_length", None)}
    return types, alias, contextes


def connu(nom, dispo):
    return not dispo or nom in dispo or nom in ALIAS


def modele_ok(nom, dispo):
    if connu(nom, dispo):
        return nom
    for repli in (MODELES["raisonnement"], MODELES["secours"]):
        if repli in dispo:
            return repli
    return next(iter(dispo))


def modele_de_type(cat, type_voulu, indices=()):
    for mid, t in cat.items():
        if t == type_voulu:
            return mid
    for mid in cat:
        if any(i in mid.lower() for i in indices):
            return mid
    return None


def modele_ocr(cat):
    """Modèle OCR utilisable dans le chat, sinon le modèle vision."""
    for nom in CANDIDATS_OCR:
        if connu(nom, cat):
            return nom
    autre = modele_de_type(cat, "image-to-text")
    if autre and "mistral-ocr" not in autre:
        return autre
    return modele_ok(MODELES["vision"], cat)


def modele_ocr_pdf(cat):
    """Mistral OCR (route /v1/ocr) s'il est ouvert sur ton compte."""
    for nom in list(cat) + list(ALIAS):
        if "mistral-ocr" in nom:
            return nom
    return None


def modeles_de_chat(cat):
    exclus = ("text-embeddings-inference", "text-classification", "automatic-speech-recognition")
    return sorted(m for m, t in cat.items() if t not in exclus and "embed" not in m and "rerank" not in m)


# ---------------------------------------------------------------------------
# Fichiers joints
# ---------------------------------------------------------------------------
def data_url(data: bytes, mime: str):
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


def sauver_image(data: bytes, nom: str):
    ext = Path(nom).suffix.lower() or ".png"
    chemin = FICHIERS / f"{uuid.uuid4().hex}{ext}"
    chemin.write_bytes(data)
    return str(chemin)


def mime_de(chemin):
    ext = Path(chemin).suffix.lower().lstrip(".")
    return "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext or 'png'}"


def ocr_image(client, url, cat):
    r = client.chat.completions.create(
        model=modele_ocr(cat),
        messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}],
        temperature=0, max_tokens=4096)
    return r.choices[0].message.content or ""


def lire_pdf(client, data: bytes, cat, statut=None):
    import pymupdf

    doc = pymupdf.open(stream=data, filetype="pdf")
    pages = list(doc)[:MAX_PAGES_PDF]
    texte = "\n".join(p.get_text() for p in pages).strip()
    if len(texte) > 50 * len(pages):
        return texte, False
    # 1) Mistral OCR sur le PDF entier (meilleur pour les tableaux), s'il est disponible
    mistral = modele_ocr_pdf(cat)
    if mistral:
        try:
            if statut:
                statut.update(label="OCR du PDF (Mistral OCR)…")
            import urllib.request
            corps = json.dumps({"model": mistral, "pages": list(range(len(pages))),
                                "document": {"type": "document_url",
                                             "document_url": data_url(data, "application/pdf")}}).encode()
            req = urllib.request.Request(f"{BASE_URL}/ocr", data=corps, method="POST", headers={
                "Authorization": f"Bearer {client.api_key}", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=600) as rep:
                resultat = json.loads(rep.read())
            return "\n\n".join(f"--- Page {pg['index'] + 1} ---\n{pg['markdown']}"
                                for pg in resultat["pages"]), True
        except Exception:
            pass  # on passe à l'OCR page par page
    # 2) OCR page par page dans le chat (≈200 DPI, grand côté ≤ 1540 px, recommandé par la doc)
    morceaux = []
    for i, p in enumerate(pages, 1):
        if statut:
            statut.update(label=f"OCR de la page {i}/{len(pages)}…")
        zoom = min(200 / 72, 1540 / max(p.rect.width, p.rect.height))
        png = p.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("png")
        morceaux.append(f"--- Page {i} ---\n" + ocr_image(client, data_url(png, "image/png"), cat))
    return "\n\n".join(morceaux), True


def lire_docx(data: bytes):
    import docx
    d = docx.Document(io.BytesIO(data))
    return "\n".join(p.text for p in d.paragraphs)


def lire_fichier_texte(client, nom, data, cat, statut=None):
    """Texte d'un fichier non-image. Renvoie (texte, ocr_utilise)."""
    nom_l = nom.lower()
    if nom_l.endswith(".pdf"):
        return lire_pdf(client, data, cat, statut)
    if nom_l.endswith(".docx"):
        return lire_docx(data), False
    return data.decode("utf-8", errors="replace"), False


# ---------------------------------------------------------------------------
# Projets : base de documents (recherche par embeddings, stockée localement)
# ---------------------------------------------------------------------------
def decouper(texte):
    texte = re.sub(r"\n{3,}", "\n\n", texte).strip()
    morceaux, debut = [], 0
    while debut < len(texte):
        fin = min(len(texte), debut + TAILLE_MORCEAU)
        if fin < len(texte):
            coupe = texte.rfind("\n", debut + TAILLE_MORCEAU // 2, fin)
            fin = coupe if coupe > 0 else fin
        morceaux.append(texte[debut:fin].strip())
        if fin >= len(texte):
            break
        debut = max(fin - CHEVAUCHEMENT, debut + 1)
    return [m for m in morceaux if m]


def vectoriser(client, textes, cat):
    modele = (MODELES["embeddings"] if connu(MODELES["embeddings"], cat)
              else modele_de_type(cat, "text-embeddings-inference", ("embed",)) or MODELES["embeddings"])
    vecteurs = []
    for i in range(0, len(textes), 32):
        r = client.embeddings.create(model=modele, input=textes[i:i + 32])
        vecteurs += [np.array(d.embedding, dtype=np.float32) for d in sorted(r.data, key=lambda d: d.index)]
    return vecteurs


def indexer_document(con, client, projet_id, nom, data, cat, statut=None):
    texte, _ = lire_fichier_texte(client, nom, data, cat, statut)
    morceaux = decouper(texte)
    if not morceaux:
        raise ValueError("aucun texte trouvé")
    if statut:
        statut.update(label=f"Indexation de {nom} ({len(morceaux)} extraits)…")
    vecteurs = vectoriser(client, morceaux, cat)
    cur = con.execute("INSERT INTO documents (projet_id, nom, cree) VALUES (?,?,?)", (projet_id, nom, time.time()))
    doc_id = cur.lastrowid
    con.executemany("INSERT INTO morceaux (doc_id, projet_id, texte, vecteur) VALUES (?,?,?,?)",
                    [(doc_id, projet_id, t, v.tobytes()) for t, v in zip(morceaux, vecteurs)])
    con.commit()
    return len(morceaux)


def chercher_dans_projet(con, client, projet_id, question, cat):
    lignes = con.execute("""SELECT m.texte, m.vecteur, d.nom FROM morceaux m
        JOIN documents d ON d.id = m.doc_id WHERE m.projet_id=?""", (projet_id,)).fetchall()
    if not lignes or not question.strip():
        return []
    q = vectoriser(client, [question], cat)[0]
    mat = np.stack([np.frombuffer(l[1], dtype=np.float32) for l in lignes])
    scores = mat @ q / (np.linalg.norm(mat, axis=1) * np.linalg.norm(q) + 1e-9)
    meilleurs = np.argsort(-scores)[:NB_EXTRAITS]
    return [{"titre": lignes[i][2], "texte": lignes[i][0], "score": float(scores[i])} for i in meilleurs]


# ---------------------------------------------------------------------------
# Recherche web (DuckDuckGo, optionnelle)
# ---------------------------------------------------------------------------
def requete_web(client, texte, historique, cat):
    """Requête de recherche, ou None si le web n'est pas utile pour cette demande."""
    force = bool(MOTS_WEB.search(texte or ""))
    contexte = "\n".join(f"{m['role']}: {m['affichage'][:300]}" for m in historique[-4:])
    try:
        r = client.chat.completions.create(
            model=modele_ok(MODELES["rapide"], cat),
            messages=[{"role": "system", "content": (
                f"Date du jour : {dt.date.today().strftime('%d/%m/%Y')}.\n"
                "Décide si répondre à la dernière demande nécessite une recherche sur internet : actualité, "
                "faits récents ou précis à vérifier, chiffres, prix, dates, horaires, personnes, organismes, "
                "lois, produits, ou demande explicite de chercher.\n"
                "Si oui, écris UNE requête de moteur de recherche (5 à 10 mots, sans guillemets).\n"
                "Si non (conversation, rédaction, correction, reformulation, traduction, code, calcul, "
                "explication générale bien établie, travail sur un fichier joint), écris exactement AUCUNE.\n"
                "Réponds uniquement par la requête ou par AUCUNE.")},
                {"role": "user", "content": f"{contexte}\nuser: {texte[:2000]}"}],
            temperature=0, max_tokens=30)
        q = (r.choices[0].message.content or "").strip().strip('"«»')
        if q.upper().startswith("AUCUNE"):
            return texte[:200] if force else None
        return q or texte[:200]
    except Exception:
        return texte[:200]


def lire_page(url):
    import trafilatura
    from trafilatura.settings import use_config
    config = use_config()
    config.set("DEFAULT", "DOWNLOAD_TIMEOUT", "6")
    try:
        html = trafilatura.fetch_url(url, config=config)
        return trafilatura.extract(html) if html else None
    except Exception:
        return None


def recherche_web(requete, n=5, pages_lues=3):
    from concurrent.futures import ThreadPoolExecutor
    from ddgs import DDGS
    bruts = DDGS().text(requete, max_results=n + 5, region="fr-fr")
    # Écarte les publicités (liens de suivi Bing / DuckDuckGo) et les liens non web
    resultats = [r for r in bruts
                 if r.get("href", "").startswith("http")
                 and "bing.com/aclick" not in r["href"]
                 and "duckduckgo.com/y.js" not in r["href"]][:n]
    # Lecture des premières pages en parallèle (6 s maximum par page)
    with ThreadPoolExecutor(max_workers=max(1, pages_lues)) as pool:
        contenus = list(pool.map(lire_page, [r["href"] for r in resultats[:pages_lues]]))
    sources = []
    for i, r in enumerate(resultats):
        texte = r.get("body", "")
        if i < len(contenus) and contenus[i]:
            texte = contenus[i][:4000]
        sources.append({"titre": r.get("title", ""), "url": r.get("href", ""), "texte": texte})
    return sources


# ---------------------------------------------------------------------------
# Routage
# ---------------------------------------------------------------------------
def classer_demande(client, texte, cat):
    try:
        r = client.chat.completions.create(
            model=modele_ok(MODELES["rapide"], cat),
            messages=[
                {"role": "system", "content": (
                    "Classe la demande de l'utilisateur. Réponds par un seul mot :\n"
                    "SIMPLE = reformuler, corriger l'orthographe, traduire une phrase, "
                    "question factuelle courte, petit message.\n"
                    "COMPLEXE = raisonnement, analyse, calcul, code, rédaction longue, "
                    "synthèse de document, question scientifique ou technique.")},
                {"role": "user", "content": texte[:3000]}],
            temperature=0, max_tokens=5)
        return "SIMPLE" if "SIMPLE" in (r.choices[0].message.content or "").upper() else "COMPLEXE"
    except Exception:
        return "COMPLEXE"


def router(client, texte, a_image, cat, contexte_long):
    if a_image and MOTS_OCR.search(texte or ""):
        return MODELES["ocr"], "image à transcrire → OCR"
    if a_image:
        return MODELES["vision"], "image jointe → modèle vision"
    if contexte_long:
        return MODELES["raisonnement"], "documents, sources ou conversation longue"
    if classer_demande(client, texte, cat) == "SIMPLE":
        return MODELES["rapide"], "demande simple → modèle rapide"
    return MODELES["raisonnement"], "demande complexe → modèle de raisonnement"


# ---------------------------------------------------------------------------
# Mémoire
# ---------------------------------------------------------------------------
def extraire_souvenir(client, texte, cat):
    r = client.chat.completions.create(
        model=modele_ok(MODELES["rapide"], cat),
        messages=[{"role": "system", "content": (
            "L'utilisateur demande de retenir une information. Reformule-la en UNE phrase courte, "
            "à la 2e personne du singulier côté assistant (ex. « Préfère des réponses courtes. »). "
            "Réponds uniquement par cette phrase.")},
            {"role": "user", "content": texte}],
        temperature=0, max_tokens=80)
    return (r.choices[0].message.content or "").strip()


def prompt_systeme(con, projet):
    morceaux = [SYSTEM_PROMPT, f"Date du jour : {dt.date.today().strftime('%d/%m/%Y')}."]
    profil = reglage(con, "profil").strip()
    consignes = reglage(con, "consignes").strip()
    if profil:
        morceaux.append("Ce que tu sais de l'utilisateur (à utiliser seulement quand c'est pertinent) :\n" + profil)
    if consignes:
        morceaux.append("Consignes permanentes de l'utilisateur :\n" + consignes)
    if projet and (projet[2] or "").strip():
        morceaux.append(f"Consignes du projet « {projet[1]} » :\n{projet[2]}")
    return "\n\n".join(morceaux)


# ---------------------------------------------------------------------------
# Longueur des conversations
# ---------------------------------------------------------------------------
def capacite(modele):
    """Nombre de tokens qu'on peut envoyer au modèle (marge de 10 % + place pour la réponse)."""
    ctx = CONTEXTES.get(modele) or CONTEXTES.get(ALIAS.get(modele)) or CONTEXTE_PAR_DEFAUT
    return int(ctx * 0.9) - RESERVE_REPONSE


def tokens(contenu):
    if isinstance(contenu, str):
        return len(contenu) // CARS_PAR_TOKEN + 4
    return sum(len(p.get("text", "")) // CARS_PAR_TOKEN if p.get("type") == "text" else TOKENS_PAR_IMAGE
               for p in contenu) + 4


def tronquer(contenu, max_tokens):
    note = "\n\n[… suite coupée : contenu trop long pour le modèle]"
    max_cars = max(1000, max_tokens * CARS_PAR_TOKEN - len(note))
    if isinstance(contenu, str):
        return contenu[:max_cars] + note
    images = sum(1 for p in contenu if p.get("type") != "text")
    max_cars = max(1000, max_cars - images * TOKENS_PAR_IMAGE * CARS_PAR_TOKEN)
    return [dict(p, text=p["text"][:max_cars] + note) if p.get("type") == "text" else p for p in contenu]


def ajuster_longueur(messages, modele):
    """Garde le prompt système et la question ; retire les plus anciens messages si c'est trop long.
    Renvoie (messages, nb de messages retirés, question tronquée ?)."""
    budget = capacite(modele)
    systeme, historique, question = messages[0], messages[1:-1], messages[-1]
    tronque = False
    place_question = budget - tokens(systeme["content"])
    if tokens(question["content"]) > place_question:
        question = dict(question, content=tronquer(question["content"], place_question))
        tronque = True
    reste = budget - tokens(systeme["content"]) - tokens(question["content"])
    garde = []
    for m in reversed(historique):
        t = tokens(m["content"])
        if t > reste:
            break
        garde.insert(0, m)
        reste -= t
    # L'historique doit commencer par une question de l'utilisateur
    while garde and garde[0]["role"] != "user":
        garde.pop(0)
    return [systeme] + garde + [question], len(historique) - len(garde), tronque


# ---------------------------------------------------------------------------
# Résumés des conversations (un fichier Markdown par conversation)
# ---------------------------------------------------------------------------
ENTETE_RESUME = re.compile(r"<!-- couvre jusqu'au message (\d+) -->\n")


def chemin_resume(conv_id):
    return RESUMES / f"conversation_{conv_id}.md"


def lire_resume(conv_id):
    """(texte du résumé, id du dernier message résumé)."""
    chemin = chemin_resume(conv_id)
    if not chemin.exists():
        return "", 0
    s = chemin.read_text(encoding="utf-8")
    m = ENTETE_RESUME.match(s)
    return (s[m.end():].strip(), int(m.group(1))) if m else (s.strip(), 0)


def ecrire_resume(conv_id, texte, dernier_id):
    RESUMES.mkdir(parents=True, exist_ok=True)
    chemin_resume(conv_id).write_text(f"<!-- couvre jusqu'au message {dernier_id} -->\n{texte.strip()}\n",
                                      encoding="utf-8")


@st.cache_resource
def _verrous_resume():
    import threading
    return {}, threading.Lock()


def verrou_resume(conv_id):
    import threading
    verrous, general = _verrous_resume()
    with general:
        return verrous.setdefault(conv_id, threading.Lock())


def mettre_a_jour_resume(client, cat, conv_id, titre, messages):
    """Ajoute au résumé les messages qui n'y sont pas encore, par lots."""
    resume, dernier = lire_resume(conv_id)
    nouveaux = [m for m in messages if m["id"] > dernier]
    modele = modele_ok(MODELES["resume"], cat)
    while nouveaux:
        lot, blocs, taille = [], [], 0
        for m in nouveaux:
            texte = (m["contenu"] if m["role"] == "user" else m["affichage"]) or ""
            bloc = f"**{'Utilisateur' if m['role'] == 'user' else 'Assistant'}** : {texte[:6000]}"
            if lot and taille + len(bloc) > 60000:
                break
            lot.append(m)
            blocs.append(bloc)
            taille += len(bloc)
        echanges = "\n\n".join(blocs)
        r = client.chat.completions.create(
            model=modele,
            messages=[{"role": "system", "content": (
                "Tu tiens à jour le résumé d'une conversation entre un utilisateur et un assistant. "
                "On te donne le résumé actuel (éventuellement vide) et les nouveaux échanges. "
                "Écris le résumé complet mis à jour, en français, en Markdown, avec ces rubriques :\n"
                "## Sujets abordés\n## Faits, chiffres et décisions\n## Préférences et demandes de l'utilisateur\n"
                "## Questions en suspens\n"
                "Garde les informations précises (noms, dates, chiffres, fichiers, sources). "
                "N'ajoute rien qui n'a pas été dit dans la conversation : pas de suggestion ni de déduction. "
                "Laisse une rubrique vide (« — ») s'il n'y a rien à y mettre. 800 mots maximum. Réponds uniquement par le résumé.")},
                {"role": "user", "content": f"Conversation : « {titre} »\n\n### Résumé actuel\n"
                                            f"{resume or '(aucun)'}\n\n### Nouveaux échanges\n{echanges}"}],
            temperature=0.2, max_tokens=4000)
        texte = (r.choices[0].message.content or "").strip()
        if not texte:
            raise RuntimeError("le modèle a renvoyé un résumé vide")
        resume, dernier = texte, lot[-1]["id"]
        ecrire_resume(conv_id, resume, dernier)
        nouveaux = nouveaux[len(lot):]
    return resume, dernier


def resumer(client, cat, conv_id, titre, messages, attendre=True):
    """Met à jour le résumé ; sans `attendre`, ne fait rien si une mise à jour est déjà en cours."""
    verrou = verrou_resume(conv_id)
    if not verrou.acquire(blocking=attendre):
        return None
    try:
        return mettre_a_jour_resume(client, cat, conv_id, titre, messages)
    finally:
        verrou.release()


def resumer_en_arriere_plan(client, cat, conv_id, titre, messages):
    import threading
    verrou = verrou_resume(conv_id)
    if not verrou.acquire(blocking=False):
        return  # une mise à jour est déjà en cours

    def tache():
        try:
            mettre_a_jour_resume(client, cat, conv_id, titre, messages)
        except Exception:
            pass  # nouvel essai au prochain message
        finally:
            verrou.release()
    threading.Thread(target=tache, daemon=True).start()


# ---------------------------------------------------------------------------
# Génération (flux + raisonnement)
# ---------------------------------------------------------------------------
def generer(client, modele, messages):
    zone_raison = st.empty()
    zone_texte = st.empty()
    texte, raison, exp_zone = "", "", None
    flux = client.chat.completions.create(model=modele, messages=messages, stream=True, temperature=0.4)
    for morceau in flux:
        if not morceau.choices:
            continue
        d = morceau.choices[0].delta
        r = getattr(d, "reasoning_content", None) or getattr(d, "reasoning", None)
        if r:
            raison += r
            if exp_zone is None:
                exp_zone = zone_raison.expander("Raisonnement du modèle", expanded=False).empty()
            exp_zone.markdown(raison)
        if d.content:
            texte += d.content
            zone_texte.markdown(texte + "▌")
    zone_texte.markdown(texte)
    return texte, raison


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
def export_markdown(titre, messages):
    lignes = [f"# {titre}\n"]
    for m in messages:
        qui = "Moi" if m["role"] == "user" else f"Assistant ({m['modele']})"
        lignes.append(f"## {qui}\n\n{m['affichage']}\n")
        for s in m["sources"]:
            if s.get("url"):
                lignes.append(f"- [{s['titre']}]({s['url']})")
    return "\n".join(lignes)


def export_docx(titre, messages):
    import docx
    d = docx.Document()
    d.add_heading(titre, level=1)
    for m in messages:
        qui = "Moi" if m["role"] == "user" else f"Assistant ({m['modele']})"
        d.add_heading(qui, level=2)
        for para in m["affichage"].split("\n"):
            p = para.strip()
            if p.startswith("#"):
                d.add_heading(p.lstrip("#").strip(), level=3)
            elif p.startswith(("- ", "* ")):
                d.add_paragraph(p[2:].replace("**", ""), style="List Bullet")
            elif p:
                d.add_paragraph(p.replace("**", ""))
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Fenêtres de réglage
# ---------------------------------------------------------------------------
@st.dialog("Mémoire et consignes", width="large")
def fenetre_memoire(con):
    st.caption("Ces informations sont ajoutées au début de chaque conversation. "
               "Tu peux aussi écrire « souviens-toi que… » dans le chat.")
    profil = st.text_area("Ce que l'assistant sait de toi", reglage(con, "profil"), height=180,
                          placeholder="Ex. : Enseignant-chercheur, chef de département…")
    consignes = st.text_area("Consignes permanentes", reglage(con, "consignes"), height=120,
                             placeholder="Ex. : Réponds de façon concise, sans listes inutiles.")
    if st.button("Enregistrer", type="primary"):
        set_reglage(con, "profil", profil)
        set_reglage(con, "consignes", consignes)
        st.rerun()


@st.dialog("Résumé de la conversation", width="large")
def fenetre_resume(client, cat, conv_id, titre, messages):
    resume, dernier = lire_resume(conv_id)
    restants = sum(1 for m in messages if m["id"] > dernier)
    st.caption(f"Mis à jour automatiquement tous les {RESUME_TOUS_LES} messages. "
               f"Il remplace les anciens messages quand la conversation devient trop longue.\n\n"
               f"Fichier : {chemin_resume(conv_id)}")
    if resume:
        st.markdown(resume)
    else:
        st.info("Pas encore de résumé pour cette conversation.")
    if restants:
        st.caption(f"{restants} message(s) récent(s) pas encore inclus.")
    c1, c2 = st.columns(2)
    if restants and c1.button("Mettre à jour maintenant", type="primary", use_container_width=True):
        try:
            with st.spinner("Résumé en cours…"):
                resumer(client, cat, conv_id, titre, messages)
        except Exception as e:
            st.error(f"Résumé impossible : {e}")
        else:
            st.rerun(scope="fragment")
    if resume:
        c2.download_button("Télécharger (.md)", f"# Résumé — {titre}\n\n{resume}\n",
                           file_name=f"Résumé - {titre[:40]}.md", use_container_width=True)


@st.dialog("Projet", width="large")
def fenetre_projet(con, client, cat, projet_id):
    if projet_id is None:
        nom = st.text_input("Nom du nouveau projet")
        if st.button("Créer", type="primary") and nom.strip():
            cur = con.execute("INSERT INTO projets (nom, instructions, cree) VALUES (?,?,?)",
                              (nom.strip(), "", time.time()))
            con.commit()
            st.session_state.projet_id = cur.lastrowid
            st.session_state.pop("conv_id", None)
            st.rerun()
        return

    _, nom, instructions = con.execute("SELECT id, nom, instructions FROM projets WHERE id=?",
                                       (projet_id,)).fetchone()
    nouveau_nom = st.text_input("Nom", nom)
    nouvelles = st.text_area("Consignes du projet", instructions or "", height=120,
                             placeholder="Ex. : Ce projet concerne la thèse DARE. Utilise un ton scientifique.")
    if st.button("Enregistrer", type="primary"):
        con.execute("UPDATE projets SET nom=?, instructions=? WHERE id=?", (nouveau_nom, nouvelles, projet_id))
        con.commit()
        st.rerun()

    st.divider()
    st.markdown("**Documents du projet**")
    st.caption("Ils sont découpés et indexés sur ton PC ; les passages utiles sont retrouvés à chaque question.")
    docs = con.execute("""SELECT d.id, d.nom, COUNT(m.id) FROM documents d
        LEFT JOIN morceaux m ON m.doc_id=d.id WHERE d.projet_id=? GROUP BY d.id""", (projet_id,)).fetchall()
    for did, dnom, n in docs:
        c1, c2 = st.columns([5, 1])
        c1.write(f"📄 {dnom} — {n} extraits")
        if c2.button("Retirer", key=f"rmdoc{did}"):
            con.execute("DELETE FROM morceaux WHERE doc_id=?", (did,))
            con.execute("DELETE FROM documents WHERE id=?", (did,))
            con.commit()
            st.rerun()
    ajouts = st.file_uploader("Ajouter des documents", type=["pdf", "txt", "md", "docx", "csv"],
                              accept_multiple_files=True)
    if ajouts and st.button("Indexer"):
        statut = st.status("Indexation…")
        for f in ajouts:
            try:
                n = indexer_document(con, client, projet_id, f.name, f.getvalue(), cat, statut)
                statut.write(f"{f.name} : {n} extraits")
            except Exception as e:
                statut.write(f"{f.name} : échec ({e})")
        statut.update(label="Indexation terminée", state="complete")
        st.rerun()

    st.divider()
    if st.button("Supprimer ce projet et ses conversations"):
        for (cid,) in con.execute("SELECT id FROM conversations WHERE projet_id=?", (projet_id,)).fetchall():
            supprimer_conversation(con, cid)
        con.execute("DELETE FROM morceaux WHERE projet_id=?", (projet_id,))
        con.execute("DELETE FROM documents WHERE projet_id=?", (projet_id,))
        con.execute("DELETE FROM projets WHERE id=?", (projet_id,))
        con.commit()
        st.session_state.projet_id = None
        st.session_state.pop("conv_id", None)
        st.rerun()


# ---------------------------------------------------------------------------
# Traitement d'un message
# ---------------------------------------------------------------------------
def traiter(con, client, cat, conv_id, projet, choix_modele, web, texte, contenu, images, affichage, historique):
    """Génère et enregistre la réponse. `contenu` = texte + contenu des fichiers ; `images` = chemins."""
    with st.chat_message("user"):
        st.markdown(affichage or "_(fichier joint)_")
        for chemin in images:
            st.image(chemin, width=320)

    with st.chat_message("assistant"):
        statut = st.status("Préparation…", expanded=False)
        sources, contexte = [], ""

        if projet:
            statut.update(label="Recherche dans les documents du projet…")
            try:
                extraits = chercher_dans_projet(con, client, projet[0], texte or contenu[:2000], cat)
            except Exception as e:
                extraits = []
                st.warning(f"Recherche dans le projet impossible : {e}")
            if extraits:
                contexte += "\n\n### Extraits des documents du projet\n" + "\n\n".join(
                    f"[{i}] ({x['titre']})\n{x['texte']}" for i, x in enumerate(extraits, 1))
                sources += [{"titre": x["titre"], "url": ""} for x in extraits]

        requete = None
        if web:
            statut.update(label="Recherche web utile ?")
            requete = requete_web(client, texte or contenu[:300], historique, cat)
        if requete:
            statut.update(label=f"Recherche web : {requete}")
            try:
                pages = recherche_web(requete)
            except Exception as e:
                pages = []
                st.warning(f"Recherche web impossible : {e}")
            if pages:
                debut = len(sources) + 1
                contexte += "\n\n### Résultats de recherche web (requête : " + requete + ")\n" + "\n\n".join(
                    f"[{debut + i}] {p['titre']} — {p['url']}\n{p['texte']}" for i, p in enumerate(pages))
                sources += [{"titre": p["titre"], "url": p["url"]} for p in pages]

        # Choix du modèle
        longueur = len(contenu) + len(contexte) + sum(len(m["contenu"] or "") for m in historique)
        if choix_modele == "Automatique":
            statut.update(label="Choix du modèle…")
            modele, raison = router(client, texte, bool(images), cat, longueur > 6000 or bool(contexte))
        else:
            modele, raison = choix_modele, "choix manuel"
        modele = modele_ocr(cat) if modele == MODELES["ocr"] else modele_ok(modele, cat)

        raisonnement = ""
        if images and (raison.endswith("OCR") or modele in CANDIDATS_OCR or cat.get(modele) == "image-to-text"):
            statut.update(label=f"{modele} — {raison}", state="complete")
            reponse = "\n\n".join(ocr_image(client, data_url(Path(c).read_bytes(), mime_de(c)), cat) for c in images)
            st.markdown(reponse)
        else:
            messages = [{"role": "system", "content": prompt_systeme(con, projet)}]
            messages += [{"role": m["role"], "content": m["contenu"]} for m in historique]
            texte_envoye = (contenu or "Décris cette image.") + (
                ("\n\n---\nInformations disponibles pour répondre :" + contexte) if contexte else "")
            if images:
                parts = [{"type": "text", "text": texte_envoye}]
                parts += [{"type": "image_url", "image_url": {"url": data_url(Path(c).read_bytes(), mime_de(c))}}
                          for c in images]
                messages.append({"role": "user", "content": parts})
            else:
                messages.append({"role": "user", "content": texte_envoye})
            complets = messages
            messages, retires, tronque = ajuster_longueur(complets, modele)
            resume = ""
            if retires:
                # Les messages retirés sont remplacés par le résumé de la conversation
                resume, couvert = lire_resume(conv_id)
                if couvert < historique[retires - 1]["id"]:
                    statut.update(label="Résumé des anciens messages…")
                    try:
                        resume, couvert = resumer(client, cat, conv_id, conversation(con, conv_id)[1], historique)
                    except Exception as e:
                        st.warning(f"Résumé impossible : {e}")
                if resume:
                    complets = [dict(complets[0], content=complets[0]["content"] + (
                        "\n\n## Résumé des échanges précédents de cette conversation\n"
                        "(Les messages les plus anciens ne te sont plus transmis ; voici leur résumé.)\n" + resume))
                    ] + complets[1:]
                    messages, retires, tronque = ajuster_longueur(complets, modele)
            # Affiché en notification : la page est rafraîchie juste après la réponse
            notes = []
            if retires:
                notes.append(f"Conversation longue : les {retires} plus anciens messages "
                             + ("sont remplacés par leur résumé." if resume else "n'ont pas été transmis au modèle."))
            if tronque:
                notes.append("Contenu trop long pour le modèle : seul le début a été transmis.")
            if notes:
                st.session_state.toast = " ".join(notes)
            statut.update(label=f"{modele} — {raison}", state="complete")
            try:
                reponse, raisonnement = generer(client, modele, messages)
            except Exception as e:
                secours = modele_ok(MODELES["secours"], cat)
                st.warning(f"Erreur avec {modele} ({e}). Nouvel essai avec {secours}.")
                modele, raison = secours, "secours après erreur"
                reponse, raisonnement = generer(client, modele, messages)

    ajouter_message(con, conv_id, "user", contenu + "\n[image jointe]" * len(images), affichage, images=images)
    ajouter_message(con, conv_id, "assistant", reponse, reponse, modele, raison,
                    raisonnement=raisonnement or None, sources=sources)

    # Titre automatique
    if not historique:
        titre = (texte or affichage or "Conversation")[:50]
        try:
            r = client.chat.completions.create(
                model=modele_ok(MODELES["rapide"], cat),
                messages=[{"role": "system", "content": "Donne un titre de 3 à 6 mots à cette conversation, sans guillemets ni point."},
                          {"role": "user", "content": (texte or affichage)[:1500]}],
                temperature=0, max_tokens=20)
            titre = (r.choices[0].message.content or titre).strip().strip('"«» .')[:60] or titre
        except Exception:
            pass
        renommer(con, conv_id, titre)

    # Mémoire « souviens-toi »
    if texte and MOTS_MEMOIRE.search(texte):
        try:
            souvenir = extraire_souvenir(client, texte, cat)
            if souvenir:
                profil = reglage(con, "profil").strip()
                set_reglage(con, "profil", (profil + "\n" if profil else "") + "- " + souvenir)
                st.session_state.toast = (st.session_state.get("toast", "") + f"  \nMémorisé : {souvenir}").strip()
        except Exception:
            pass

    # Résumé de la conversation, mis à jour en arrière-plan tous les RESUME_TOUS_LES messages
    tous = charger_messages(con, conv_id)
    if sum(1 for m in tous if m["id"] > lire_resume(conv_id)[1]) >= RESUME_TOUS_LES:
        resumer_en_arriere_plan(client, cat, conv_id, conversation(con, conv_id)[1], tous)


def preparer(client, cat, texte, fichiers):
    """Fichiers joints → (contenu, images, affichage)."""
    contenu, images = texte, []
    statut = None
    for f in fichiers:
        data = f.getvalue()
        if (f.type or "").startswith("image/"):
            images.append(sauver_image(data, f.name))
        else:
            if statut is None:
                statut = st.status("Lecture des fichiers…")
            doc_txt, ocr = lire_fichier_texte(client, f.name, data, cat, statut)
            contenu += f"\n\n[Contenu du fichier « {f.name} »{' (OCR)' if ocr else ''}]\n{doc_txt}"
    if statut:
        statut.update(state="complete")
    affichage = texte + "".join(f"\n\n📎 {f.name}" for f in fichiers if not (f.type or "").startswith("image/"))
    return contenu, images, affichage


def transcrire(client, cat, audio):
    modele = modele_de_type(cat, "automatic-speech-recognition", ("whisper", "speech", "asr", "voxtral"))
    if not modele:
        raise RuntimeError("aucun modèle de transcription disponible sur ton compte")
    r = client.audio.transcriptions.create(model=modele, file=("dictee.wav", audio.getvalue(), "audio/wav"),
                                           language="fr")
    return r.text


# ---------------------------------------------------------------------------
# Interface
# ---------------------------------------------------------------------------
def main():
    st.set_page_config(page_title="Albert Chat", page_icon="💬", layout="wide")
    con = db()
    client = client_albert()
    if client is None:
        st.error("Clé API introuvable. Définis la variable d'environnement ALBERT_API_KEY puis relance.")
        st.stop()
    cat, alias, contextes = catalogue(client)
    ALIAS.clear()
    ALIAS.update(alias)
    CONTEXTES.clear()
    CONTEXTES.update(contextes)

    if "toast" in st.session_state:
        st.toast(st.session_state.pop("toast"))

    # ---------------- Barre latérale
    with st.sidebar:
        st.title("Albert Chat")

        projets = con.execute("SELECT id, nom, instructions FROM projets ORDER BY nom").fetchall()
        ids = [None] + [p[0] for p in projets]
        noms = {None: "— Sans projet —", **{p[0]: f"📁 {p[1]}" for p in projets}}
        st.session_state.setdefault("projet_id", None)
        if st.session_state.projet_id not in ids:
            st.session_state.projet_id = None
        projet_id = st.selectbox("Projet", ids, index=ids.index(st.session_state.projet_id),
                                 format_func=lambda i: noms[i])
        if projet_id != st.session_state.projet_id:
            st.session_state.projet_id = projet_id
            st.session_state.pop("conv_id", None)
            st.rerun()
        c1, c2 = st.columns(2)
        if c1.button("Nouveau projet", use_container_width=True):
            fenetre_projet(con, client, cat, None)
        if projet_id and c2.button("Gérer le projet", use_container_width=True):
            fenetre_projet(con, client, cat, projet_id)

        if st.button("➕ Nouvelle conversation", use_container_width=True, type="primary"):
            st.session_state.conv_id = nouvelle_conversation(con, projet_id)
            st.rerun()

        recherche = st.text_input("🔍 Rechercher dans les conversations", "")
        convs = lister_conversations(con, projet_id, recherche.strip())
        if "conv_id" not in st.session_state or conversation(con, st.session_state.conv_id) is None:
            tous = lister_conversations(con, projet_id)
            st.session_state.conv_id = tous[0][0] if tous else nouvelle_conversation(con, projet_id)
        with st.container(height=320, border=False):
            for cid, titre, _ in convs:
                actif = cid == st.session_state.conv_id
                if st.button(("▸ " if actif else "") + titre, key=f"c{cid}", use_container_width=True):
                    st.session_state.conv_id = cid
                    st.session_state.pop("edition", None)
                    st.rerun()
            if recherche and not convs:
                st.caption("Aucun résultat.")

        st.divider()
        choix_modele = st.selectbox("Modèle", ["Automatique"] + (modeles_de_chat(cat) or list(MODELES.values())[:5]),
                                    help="« Automatique » choisit le modèle selon la demande.")
        web = st.toggle("Recherche web", value=True,
                        help="L'IA cherche sur internet quand la question le demande (actualité, faits à vérifier…). "
                             "Ta requête sort alors des serveurs de l'État.")
        if st.button("🧠 Mémoire et consignes", use_container_width=True):
            fenetre_memoire(con)

        conv_id = st.session_state.conv_id
        conv = conversation(con, conv_id)
        messages = charger_messages(con, conv_id)
        with st.expander("Cette conversation"):
            with st.form("renommer", clear_on_submit=True):
                t = st.text_input("Renommer")
                if st.form_submit_button("Renommer") and t.strip():
                    renommer(con, conv_id, t.strip())
                    st.rerun()
            if messages:
                if st.button("📝 Résumé", use_container_width=True):
                    fenetre_resume(client, cat, conv_id, conv[1], messages)
                st.download_button("Exporter en Markdown", export_markdown(conv[1], messages),
                                   file_name=f"{conv[1][:40]}.md", use_container_width=True)
                st.download_button("Exporter en Word", export_docx(conv[1], messages),
                                   file_name=f"{conv[1][:40]}.docx", use_container_width=True)
            if st.button("🗑️ Supprimer", use_container_width=True):
                supprimer_conversation(con, conv_id)
                st.session_state.pop("conv_id", None)
                st.rerun()
        st.caption(f"Données enregistrées dans :\n{DOSSIER}")

    projet = con.execute("SELECT id, nom, instructions FROM projets WHERE id=?", (conv[2],)).fetchone() if conv[2] else None

    # ---------------- Historique
    if not messages:
        st.markdown(f"### Bonjour 👋\nQue puis-je faire pour toi{' dans le projet « ' + projet[1] + ' »' if projet else ''} ?")
    dernier_user = max((i for i, m in enumerate(messages) if m["role"] == "user"), default=None)
    for i, m in enumerate(messages):
        with st.chat_message(m["role"]):
            if m["role"] == "assistant" and m["raisonnement"]:
                with st.expander("Raisonnement du modèle"):
                    st.markdown(m["raisonnement"])
            st.markdown(m["affichage"] or "_(fichier joint)_")
            for chemin in m["images"]:
                if Path(chemin).exists():
                    st.image(chemin, width=320)
            if m["role"] == "assistant":
                if m["sources"]:
                    liens = [f"[{k}] [{s['titre']}]({s['url']})" if s.get("url") else f"[{k}] {s['titre']}"
                             for k, s in enumerate(m["sources"], 1)]
                    with st.expander(f"Sources ({len(liens)})"):
                        st.markdown("  \n".join(liens))
                c1, c2, c3, c4 = st.columns([1, 1, 1, 5])
                with c1.popover("📋", help="Copier"):
                    st.code(m["affichage"], language="markdown", wrap_lines=True)
                if i == len(messages) - 1:
                    if c2.button("🔄", help="Régénérer la réponse", key="regen"):
                        st.session_state.action = ("regenerer", messages[dernier_user])
                        st.rerun()
                    if c3.button("✏️", help="Modifier ma question", key="edit"):
                        st.session_state.edition = messages[dernier_user]
                        st.rerun()
                if m["modele"]:
                    c4.caption(f"{m['modele']} — {m['raison']}")

    # ---------------- Modification de la dernière question
    if "edition" in st.session_state:
        m = st.session_state.edition
        with st.form("edition"):
            nouveau = st.text_area("Modifier ta question", m["affichage"], height=120)
            ok, annuler = st.columns(2)
            if ok.form_submit_button("Envoyer", type="primary"):
                st.session_state.pop("edition")
                st.session_state.action = ("modifier", m, nouveau)
                st.rerun()
            if annuler.form_submit_button("Annuler"):
                st.session_state.pop("edition")
                st.rerun()

    # ---------------- Actions en attente (régénérer / modifier)
    action = st.session_state.pop("action", None)
    if action:
        m = action[1]
        supprimer_messages_depuis(con, m["id"])
        historique = charger_messages(con, conv_id)
        if action[0] == "regenerer":
            contenu, affichage, texte = m["contenu"].replace("\n[image jointe]", ""), m["affichage"], m["affichage"]
        else:
            ancien_txt = m["affichage"]
            texte = affichage = action[2]
            contenu = m["contenu"].replace("\n[image jointe]", "").replace(ancien_txt, action[2], 1) \
                if ancien_txt and ancien_txt in m["contenu"] else action[2]
        traiter(con, client, cat, conv_id, projet, choix_modele, web, texte, contenu, m["images"], affichage, historique)
        st.rerun()

    # ---------------- Saisie (texte, fichiers, dictée)
    audio = st.audio_input("🎤 Dicter un message", label_visibility="collapsed")
    saisie = st.chat_input("Écris ton message (image, PDF, Word… acceptés)",
                           accept_file="multiple",
                           file_type=["png", "jpg", "jpeg", "webp", "pdf", "txt", "md", "csv", "docx"])

    texte, fichiers = None, []
    if audio is not None:
        empreinte = hashlib.md5(audio.getvalue()).hexdigest()
        if st.session_state.get("audio_traite") != empreinte:
            st.session_state.audio_traite = empreinte
            try:
                with st.spinner("Transcription…"):
                    texte = transcrire(client, cat, audio)
            except Exception as e:
                st.error(f"Dictée impossible : {e}")
    if saisie:
        texte, fichiers = saisie.text or "", list(saisie.files or [])

    if texte is not None and (texte.strip() or fichiers):
        st.session_state.pop("edition", None)
        contenu, images, affichage = preparer(client, cat, texte, fichiers)
        traiter(con, client, cat, conv_id, projet, choix_modele, web, texte, contenu, images, affichage, messages)
        st.rerun()


if __name__ == "__main__":
    main()
