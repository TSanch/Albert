"""
Connecteurs d'Albert Chat : Outlook (mails et agenda), Nextcloud et pCloud (fichiers).

- Outlook : Outlook « classique » installé sur le PC, piloté localement (COM). Lecture des mails et de
  l'agenda, création de brouillons. Rien n'est jamais envoyé automatiquement.
- Nextcloud et pCloud : WebDAV, en lecture. Les mots de passe sont rangés dans le coffre-fort de Windows
  (Gestionnaire d'identification), jamais dans un fichier.

Chaque outil renvoie un texte court destiné au modèle.
"""

import datetime as dt
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote, urlparse

SERVICE_COFFRE = "AlbertChat"
MAX_RESULTATS = 15
MAX_CARS_MAIL = 15000
MAX_CARS_FICHIER = 30000
MAX_OCTETS_FICHIER = 25 * 1024 * 1024
PCLOUD = {"Europe": "https://ewebdav.pcloud.com", "États-Unis": "https://webdav.pcloud.com"}


# ---------------------------------------------------------------------------
# Coffre-fort Windows
# ---------------------------------------------------------------------------
def mot_de_passe(service, identifiant):
    import keyring
    return keyring.get_password(SERVICE_COFFRE, f"{service}:{identifiant}") or ""


def enregistrer_mot_de_passe(service, identifiant, secret):
    import keyring
    keyring.set_password(SERVICE_COFFRE, f"{service}:{identifiant}", secret)


def oublier_mot_de_passe(service, identifiant):
    import keyring
    try:
        keyring.delete_password(SERVICE_COFFRE, f"{service}:{identifiant}")
    except Exception:
        pass


def sans_accents(texte):
    return "".join(c for c in unicodedata.normalize("NFD", texte or "") if unicodedata.category(c) != "Mn").lower()


# ---------------------------------------------------------------------------
# Outlook (COM)
# ---------------------------------------------------------------------------
def outlook_installe():
    import winreg
    for racine in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\OUTLOOK.EXE",
                   r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\OUTLOOK.EXE"):
        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, racine))
            return True
        except OSError:
            pass
    return False


def _mapi():
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()  # chaque fil d'exécution de Streamlit doit initialiser COM
    return win32com.client.Dispatch("Outlook.Application").GetNamespace("MAPI")


def _format_date_outlook(d):
    """Date au format attendu par les filtres d'Outlook : le format de date court de Windows."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\International") as k:
            fmt = winreg.QueryValueEx(k, "sShortDate")[0]
    except OSError:
        fmt = "dd/MM/yyyy"
    for motif, rempl in (("yyyy", "%Y"), ("yy", "%y"), ("MM", "%m"), ("M", "%m"), ("dd", "%d"), ("d", "%d")):
        fmt = re.sub(rf"(?<![%A-Za-z]){motif}(?![A-Za-z])", rempl, fmt)
    return d.strftime(fmt + " %H:%M")


def _date(valeur):
    try:
        return dt.datetime(valeur.year, valeur.month, valeur.day, valeur.hour, valeur.minute).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return str(valeur)


def _dossiers(dossier, profondeur=3):
    yield dossier
    if profondeur:
        try:
            for i in range(1, dossier.Folders.Count + 1):
                yield from _dossiers(dossier.Folders.Item(i), profondeur - 1)
        except Exception:
            pass


_CACHE_DOSSIERS = {}  # dossier racine → (heure, [(EntryID, StoreID, nom)]) : parcourir l'arborescence est lent


def _dossiers_rapide(ns, racine):
    cle = racine.EntryID
    quand, liste = _CACHE_DOSSIERS.get(cle, (0, None))
    if liste is None or time.monotonic() - quand > 600:
        liste = [(d.EntryID, d.StoreID, d.Name) for d in _dossiers(racine)]
        _CACHE_DOSSIERS[cle] = (time.monotonic(), liste)
    for entry_id, store_id, nom in liste:
        try:
            yield ns.GetFolderFromID(entry_id, store_id)
        except Exception:
            continue


def _texte(corps, n):
    return re.sub(r"\s+", " ", corps or "").strip()[:n]


def chercher_mails(requete="", jours=30, dossier="reception", non_lus=False, max_resultats=MAX_RESULTATS):
    ns = _mapi()
    racine = ns.GetDefaultFolder(5 if dossier == "envoyes" else 6)  # 5 = envoyés, 6 = boîte de réception
    limite = dt.datetime.now() - dt.timedelta(days=max(1, min(int(jours or 30), 3650)))
    mots = [m.replace("'", "''") for m in re.findall(r"[\w@.\-]{2,}", requete or "")][:6]
    champ_date = "[SentOn]" if dossier == "envoyes" else "[ReceivedTime]"
    # 1) Seulement les dates et identifiants (rapide), dans le dossier et — pour une recherche — ses sous-dossiers
    # Recherche indexée d'Outlook (ci_phrasematch, rapide) pour l'objet et le texte ; LIKE pour les noms.
    # Si l'indexation est désactivée, on se replie sur LIKE partout (plus lent).
    def filtre(operateur):
        def champ(nom, m):
            return f'"urn:schemas:httpmail:{nom}" ' + (f"ci_phrasematch '{m}'" if operateur == "ci" else f"LIKE '%{m}%'")
        return "@SQL=" + " AND ".join(
            f'({champ("subject", m)} OR {champ("textdescription", m)} OR "urn:schemas:httpmail:fromname" LIKE '
            f'\'%{m}%\' OR "urn:schemas:httpmail:displayto" LIKE \'%{m}%\')' for m in mots)
    candidats, t0 = [], time.monotonic()
    for d in _dossiers_rapide(ns, racine):
        if time.monotonic() - t0 > 20:
            break
        try:
            # L'objet « Table » d'Outlook renvoie de nombreuses lignes en un seul appel (bien plus rapide
            # que de parcourir les mails un par un)
            table = d.GetTable(f"{champ_date} >= '{_format_date_outlook(limite)}'")
            if mots:
                try:
                    table = table.Restrict(filtre("ci"))
                except Exception:
                    table = table.Restrict(filtre("like"))
            if non_lus:
                table = table.Restrict("[UnRead] = True")
            if table.EndOfTable:  # aucun mail correspondant dans ce dossier : rien à préparer
                continue
            table.Columns.RemoveAll()
            for colonne in ("EntryID", champ_date.strip("[]"), "MessageClass"):
                table.Columns.Add(colonne)
            table.Sort(champ_date, True)
            for id_, quand, classe in table.GetArray(max_resultats * 2) or ():
                if str(classe).startswith("IPM.Note"):  # mails seulement (pas les invitations, accusés…)
                    candidats.append((quand, id_, d.Name))
        except Exception:
            continue
    # 2) Détails des plus récents seulement
    candidats.sort(key=lambda x: x[0], reverse=True)
    ns_items, resultats = ns, []
    for quand, id_, nom_dossier in candidats[:max_resultats]:
        try:
            it = ns_items.GetItemFromID(id_)
            resultats.append({"id": id_, "date": _date(quand), "dossier": nom_dossier, "de": it.SenderName,
                              "a": _texte(it.To, 150), "objet": it.Subject, "non_lu": bool(it.UnRead),
                              "pieces_jointes": it.Attachments.Count, "extrait": _texte(it.Body, 300)})
        except Exception:
            continue
    if not resultats:
        return f"Aucun mail trouvé ({'envoyés' if dossier == 'envoyes' else 'reçus'}, {jours} derniers jours" \
               + (f", mots : {requete}" if requete else "") + ")."
    return "\n\n".join(
        f"[mail id={r['id']}] {r['date']} — de {r['de']} à {r['a']} — « {r['objet']} »"
        f"{' (non lu)' if r['non_lu'] else ''}{f' — {r['pieces_jointes']} pièce(s) jointe(s)' if r['pieces_jointes'] else ''}"
        f" — dossier {r['dossier']}\n{r['extrait']}" for r in resultats)


def lire_mail(id):
    it = _mapi().GetItemFromID(id)
    pj = [it.Attachments.Item(i).FileName for i in range(1, it.Attachments.Count + 1)]
    quand = getattr(it, "ReceivedTime", None) or getattr(it, "SentOn", None)
    return (f"Date : {_date(quand)}\nDe : {it.SenderName}\nÀ : {it.To}\nCc : {it.CC}\nObjet : {it.Subject}\n"
            f"Pièces jointes : {', '.join(pj) or 'aucune'}\n\n{(it.Body or '')[:MAX_CARS_MAIL]}")


def agenda(debut="", fin=""):
    def lire(d, defaut):
        try:
            return dt.datetime.fromisoformat(d) if d else defaut
        except ValueError:
            return defaut
    aujourd_hui = dt.datetime.combine(dt.date.today(), dt.time())
    t0 = lire(debut, aujourd_hui)
    t1 = lire(fin, t0 + dt.timedelta(days=7))
    if t1 <= t0:
        t1 = t0 + dt.timedelta(days=1)
    items = _mapi().GetDefaultFolder(9).Items  # 9 = calendrier
    items.IncludeRecurrences = True
    items.Sort("[Start]")
    items = items.Restrict(f"[Start] < '{_format_date_outlook(t1)}' AND [End] > '{_format_date_outlook(t0)}'")
    lignes, it = [], items.GetFirst()
    while it is not None and len(lignes) < 100:
        participants = _texte(getattr(it, "RequiredAttendees", ""), 200)
        lignes.append(f"- {_date(it.Start)} → {_date(it.End)} : « {it.Subject} »"
                      + (f" — lieu : {it.Location}" if it.Location else "")
                      + (f" — organisateur : {it.Organizer}" if getattr(it, "Organizer", "") else "")
                      + (f" — participants : {participants}" if participants else "")
                      + (" — journée entière" if it.AllDayEvent else ""))
        it = items.GetNext()
    periode = f"du {t0:%d/%m/%Y %H:%M} au {t1:%d/%m/%Y %H:%M}"
    return f"Agenda {periode} :\n" + ("\n".join(lignes) if lignes else "aucun rendez-vous.")


def creer_brouillon(destinataires="", objet="", corps="", cc="", repondre_a=""):
    ns = _mapi()
    if repondre_a:
        mail = ns.GetItemFromID(repondre_a).Reply()
        mail.Body = corps + "\n\n" + (mail.Body or "")
        if destinataires:
            mail.To = destinataires
    else:
        mail = ns.Application.CreateItem(0)  # 0 = mail
        mail.To = destinataires
        mail.Subject = objet
        mail.Body = corps
    if cc:
        mail.CC = cc
    if objet and repondre_a:
        mail.Subject = objet
    mail.Save()  # enregistré dans « Brouillons » ; jamais envoyé automatiquement
    return f"Brouillon enregistré dans Outlook (dossier Brouillons) : à {mail.To or '(personne)'} — « {mail.Subject} ». " \
           "Il n'a pas été envoyé : l'utilisateur doit le relire et l'envoyer lui-même."


# ---------------------------------------------------------------------------
# WebDAV (Nextcloud, pCloud)
# ---------------------------------------------------------------------------
NS = {"d": "DAV:"}
PROPRIETES = ('<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/><d:getcontentlength/>'
              '<d:getlastmodified/></d:prop></d:propfind>')


class Dav:
    def __init__(self, nom, racine, identifiant, secret):
        self.nom, self.identifiant, self.secret = nom, identifiant, secret
        self.racine = racine.rstrip("/") + "/"
        self.chemin_racine = unquote(urlparse(self.racine).path)

    @classmethod
    def nextcloud(cls, url, identifiant, secret):
        url = url.strip().rstrip("/")
        if not url.startswith("http"):
            url = "https://" + url
        url = re.sub(r"/(index\.php.*|apps/.*|remote\.php.*)$", "", url)
        return cls("Nextcloud", f"{url}/remote.php/dav/files/{quote(identifiant)}/", identifiant, secret)

    @classmethod
    def pcloud(cls, region, identifiant, secret):
        return cls("pCloud", PCLOUD.get(region, PCLOUD["Europe"]) + "/", identifiant, secret)

    def _requete(self, methode, chemin="", **kw):
        import requests
        url = chemin if chemin.startswith("http") else self.racine + quote(chemin.strip("/"))
        r = requests.request(methode, url, auth=(self.identifiant, self.secret), timeout=kw.pop("timeout", 20), **kw)
        if r.status_code == 401:
            raise PermissionError(f"{self.nom} : identifiant ou mot de passe refusé")
        r.raise_for_status()
        return r

    def _relatif(self, href):
        chemin = unquote(urlparse(href).path)
        if chemin.startswith(self.chemin_racine):
            chemin = chemin[len(self.chemin_racine):]
        return "/" + chemin.strip("/")

    def _analyser(self, xml_texte):
        elements = []
        for rep in ET.fromstring(xml_texte).findall("d:response", NS):
            href = rep.findtext("d:href", "", NS)
            prop = rep.find("d:propstat/d:prop", NS)
            if prop is None:
                continue
            dossier = prop.find("d:resourcetype/d:collection", NS) is not None
            taille = prop.findtext("d:getcontentlength", "", NS)
            modif = prop.findtext("d:getlastmodified", "", NS)
            try:
                modif = dt.datetime.strptime(modif, "%a, %d %b %Y %H:%M:%S %Z").strftime("%d/%m/%Y")
            except ValueError:
                pass
            elements.append({"chemin": self._relatif(href), "dossier": dossier,
                             "taille": int(taille) if taille.isdigit() else None, "modifie": modif})
        return elements

    def lister(self, chemin="/"):
        r = self._requete("PROPFIND", chemin, headers={"Depth": "1", "Content-Type": "text/xml"}, data=PROPRIETES)
        moi = "/" + chemin.strip("/")
        return [e for e in self._analyser(r.content) if e["chemin"].rstrip("/") != moi.rstrip("/") and e["chemin"] != moi]

    def chercher(self, requete, max_resultats=30, delai=25):
        """Recherche par nom : SEARCH de Nextcloud si disponible, sinon parcours des dossiers."""
        mots = [sans_accents(m) for m in re.findall(r"\w{2,}", requete or "")]
        if not mots:
            return []
        if self.nom == "Nextcloud":
            try:
                return self._chercher_nextcloud(requete, max_resultats)
            except Exception:
                pass
        trouves, a_voir, vus, t0 = [], ["/"], 0, time.monotonic()
        while a_voir and vus < 400 and time.monotonic() - t0 < delai and len(trouves) < max_resultats:
            chemin = a_voir.pop(0)
            vus += 1
            try:
                elements = self.lister(chemin)
            except Exception:
                continue
            for e in elements:
                if e["dossier"]:
                    a_voir.append(e["chemin"])
                if all(m in sans_accents(e["chemin"]) for m in mots):
                    trouves.append(e)
        return trouves[:max_resultats]

    def _chercher_nextcloud(self, requete, max_resultats):
        base = self.racine.split("/remote.php/")[0]
        motif = "%" + max(re.findall(r"\w{2,}", requete), key=len) + "%"
        corps = (f'<?xml version="1.0"?><d:searchrequest xmlns:d="DAV:"><d:basicsearch><d:select><d:prop>'
                 f'<d:resourcetype/><d:getcontentlength/><d:getlastmodified/></d:prop></d:select><d:from><d:scope>'
                 f'<d:href>/files/{quote(self.identifiant)}</d:href><d:depth>infinity</d:depth></d:scope></d:from>'
                 f'<d:where><d:like><d:prop><d:displayname/></d:prop><d:literal>{motif}</d:literal></d:like></d:where>'
                 f'<d:orderby/><d:limit><d:nresults>{max_resultats * 3}</d:nresults></d:limit></d:basicsearch>'
                 f'</d:searchrequest>')
        r = self._requete("SEARCH", base + "/remote.php/dav/", headers={"Content-Type": "text/xml"}, data=corps)
        mots = [sans_accents(m) for m in re.findall(r"\w{2,}", requete)]
        return [e for e in self._analyser(r.content) if all(m in sans_accents(e["chemin"]) for m in mots)][:max_resultats]

    def telecharger(self, chemin):
        r = self._requete("GET", chemin, stream=True, timeout=60)
        data = b""
        for morceau in r.iter_content(1 << 16):
            data += morceau
            if len(data) > MAX_OCTETS_FICHIER:
                raise ValueError(f"fichier trop gros (plus de {MAX_OCTETS_FICHIER // 1024 // 1024} Mo)")
        return data


def decrire_elements(service, elements, titre):
    if not elements:
        return f"{service} : {titre} — aucun élément."
    lignes = [f"- {'📁' if e['dossier'] else '📄'} {e['chemin']}"
              + (f" ({e['taille'] // 1024} Ko)" if e["taille"] else "")
              + (f" — modifié le {e['modifie']}" if e["modifie"] else "") for e in elements[:100]]
    return f"{service} : {titre}\n" + "\n".join(lignes)


# ---------------------------------------------------------------------------
# Outils proposés au modèle
# ---------------------------------------------------------------------------
def outils_disponibles(config):
    """Définitions (format OpenAI) des outils dont le connecteur est configuré."""
    outils = []
    if config.get("outlook"):
        outils += [
            {"type": "function", "function": {
                "name": "chercher_mails",
                "description": "Cherche des mails dans Outlook (boîte de réception et ses sous-dossiers, ou envoyés). "
                               "Sans mots, renvoie les plus récents.",
                "parameters": {"type": "object", "properties": {
                    "requete": {"type": "string", "description": "Mots à chercher (expéditeur, objet, contenu). Courts : 1 à 4 mots."},
                    "jours": {"type": "integer", "description": "Nombre de jours en arrière (défaut 30)."},
                    "dossier": {"type": "string", "enum": ["reception", "envoyes"]},
                    "non_lus": {"type": "boolean", "description": "Seulement les mails non lus."}}}}},
            {"type": "function", "function": {
                "name": "lire_mail",
                "description": "Lit le contenu complet d'un mail trouvé avec chercher_mails.",
                "parameters": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}},
            {"type": "function", "function": {
                "name": "agenda",
                "description": "Rendez-vous et réunions de l'agenda Outlook sur une période.",
                "parameters": {"type": "object", "properties": {
                    "debut": {"type": "string", "description": "Date ISO, ex. 2026-12-14 ou 2026-12-14T09:00 (défaut : aujourd'hui)."},
                    "fin": {"type": "string", "description": "Date ISO de fin (défaut : début + 7 jours)."}}}}},
            {"type": "function", "function": {
                "name": "creer_brouillon",
                "description": "Enregistre un brouillon de mail dans Outlook, sans l'envoyer. Seulement si l'utilisateur "
                               "demande explicitement de préparer, rédiger ou répondre à un mail.",
                "parameters": {"type": "object", "properties": {
                    "destinataires": {"type": "string", "description": "Adresses séparées par des points-virgules."},
                    "objet": {"type": "string"}, "corps": {"type": "string"}, "cc": {"type": "string"},
                    "repondre_a": {"type": "string", "description": "id du mail auquel répondre (facultatif)."}},
                    "required": ["corps"]}}},
        ]
    services = [s for s in ("nextcloud", "pcloud") if config.get(s)]
    if services:
        enum = {"type": "string", "enum": services}
        outils += [
            {"type": "function", "function": {
                "name": "chercher_fichiers", "description": "Cherche des fichiers ou dossiers par leur nom.",
                "parameters": {"type": "object", "properties": {"service": enum, "requete": {"type": "string"}},
                               "required": ["service", "requete"]}}},
            {"type": "function", "function": {
                "name": "lister_dossier", "description": "Liste le contenu d'un dossier (« / » pour la racine).",
                "parameters": {"type": "object", "properties": {"service": enum, "chemin": {"type": "string"}},
                               "required": ["service"]}}},
            {"type": "function", "function": {
                "name": "lire_fichier",
                "description": "Lit le contenu d'un fichier (PDF, Word, Excel, PowerPoint, texte, CSV…).",
                "parameters": {"type": "object", "properties": {"service": enum, "chemin": {"type": "string"}},
                               "required": ["service", "chemin"]}}},
        ]
    return outils


def client_dav(service, config):
    c = config[service]
    secret = mot_de_passe(service, c["identifiant"])
    if not secret:
        raise PermissionError(f"mot de passe {service} absent : enregistre-le dans « Connecteurs »")
    if service == "nextcloud":
        return Dav.nextcloud(c["url"], c["identifiant"], secret)
    return Dav.pcloud(c.get("region", "Europe"), c["identifiant"], secret)


def executer_outil(nom, args, config, lecteur):
    """Exécute un outil ; `lecteur(nom_fichier, octets)` transforme un fichier en texte. Renvoie du texte."""
    try:
        if nom == "chercher_mails":
            return chercher_mails(args.get("requete", ""), args.get("jours", 30), args.get("dossier", "reception"),
                                  bool(args.get("non_lus")))
        if nom == "lire_mail":
            return lire_mail(args["id"])
        if nom == "agenda":
            return agenda(args.get("debut", ""), args.get("fin", ""))
        if nom == "creer_brouillon":
            return creer_brouillon(args.get("destinataires", ""), args.get("objet", ""), args.get("corps", ""),
                                   args.get("cc", ""), args.get("repondre_a", ""))
        if nom in ("chercher_fichiers", "lister_dossier", "lire_fichier"):
            service = args.get("service") or next(s for s in ("nextcloud", "pcloud") if config.get(s))
            dav = client_dav(service, config)
            if nom == "chercher_fichiers":
                return decrire_elements(dav.nom, dav.chercher(args.get("requete", "")), f"recherche « {args.get('requete', '')} »")
            if nom == "lister_dossier":
                chemin = args.get("chemin") or "/"
                return decrire_elements(dav.nom, dav.lister(chemin), f"dossier {chemin}")
            chemin = args["chemin"]
            texte = lecteur(chemin.rsplit("/", 1)[-1], dav.telecharger(chemin))
            return f"{dav.nom} : contenu de {chemin}\n{(texte or '(fichier vide ou illisible)')[:MAX_CARS_FICHIER]}"
        return f"Outil inconnu : {nom}"
    except Exception as e:
        message = str(e).split("\n")[0][:300]
        if "Invalid class string" in message or "-2147221005" in message:
            message = "Outlook classique n'est pas disponible sur ce PC"
        return f"Erreur de l'outil {nom} : {message}"


def libelle_outil(nom, args):
    """Description courte d'un appel d'outil, pour l'afficher pendant le travail."""
    if nom == "chercher_mails":
        return "Recherche de mails" + (" non lus" if args.get("non_lus") else "") + (f" « {args.get('requete')} »" if args.get("requete") else " récents") \
               + (" envoyés" if args.get("dossier") == "envoyes" else "") + f" ({args.get('jours', 30)} jours)"
    if nom == "lire_mail":
        return "Lecture d'un mail"
    if nom == "agenda":
        return f"Agenda {args.get('debut', 'aujourd’hui')} → {args.get('fin', '+7 jours')}"
    if nom == "creer_brouillon":
        return f"Brouillon pour {args.get('destinataires') or 'réponse'} — « {args.get('objet', '')} »"
    if nom == "chercher_fichiers":
        return f"Recherche de fichiers « {args.get('requete', '')} » ({args.get('service', '')})"
    if nom == "lister_dossier":
        return f"Contenu du dossier {args.get('chemin') or '/'} ({args.get('service', '')})"
    if nom == "lire_fichier":
        return f"Lecture de {args.get('chemin', '')} ({args.get('service', '')})"
    return nom
