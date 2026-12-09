# Albert Chat (version 2)

Interface de chat locale pour les modèles d'Albert API, proche de l'application Claude : choix automatique du modèle, mémoire, projets avec documents, recherche web, dictée. Tout est enregistré sur ton PC.

## Installation (une seule fois)

```bash
pip install -r requirements.txt
```

Crée une clé API dans le Playground (menu « API Keys »), puis enregistre-la :

- **Windows (PowerShell)** : `setx ALBERT_API_KEY "ta_cle"` puis ferme et rouvre le terminal
- **macOS / Linux** : ajoute `export ALBERT_API_KEY="ta_cle"` à ton `~/.bashrc` ou `~/.zshrc`

## Lancement

```bash
streamlit run albert_chat.py
```

Le chat s'ouvre dans ton navigateur (http://localhost:8501).

Sous Windows, tu peux aussi double-cliquer sur `AlbertChat.exe`, qui doit rester dans ce dossier, à côté de `albert_chat.py` et de `.venv`. Ferme sa fenêtre noire pour arrêter l'application. Pour reconstruire l'exe :

```powershell
pip install pyinstaller
pyinstaller --onefile --console --name AlbertChat --distpath . lanceur.py
```

Si tu avais déjà utilisé la version 1, tes conversations sont reprises automatiquement.

## Fonctions

| Fonction | Où | Comment |
|---|---|---|
| Choix du modèle | Barre latérale, « Modèle » | « Automatique » ou un modèle précis |
| Style de réponse | Barre latérale, « Style » | Normal, Concis (120 mots au plus), Détaillé, Formel (registre administratif), Pédagogique. Le bouton à droite crée tes propres styles (✨), à partir de consignes ou d'un exemple de texte dont l'IA déduit la manière d'écrire. Le style choisi est retenu et indiqué sous chaque réponse ; il ne raccourcit pas les fichiers ou aperçus demandés |
| Mémoire | Bouton « 🧠 Mémoire » | Ce que l'assistant sait de toi et tes consignes, ajoutés à chaque conversation. **Mémoire automatique** (activée par défaut, interrupteur dans la même fenêtre) : après chaque message, l'assistant retient les faits durables que tu donnes sur toi (métier, projets, préférences…) et corrige ceux qui changent ; une notification « 🧠 Mémoire : … » l'indique. Rien n'est retenu des documents, du web, ni les données sensibles ; jamais de mot de passe. « Souviens-toi que… » et « oublie que… » marchent aussi |
| Fichier de mémoire | « 🧠 Mémoire » → « Fichier de mémoire » (chemin d'un fichier .md ou .txt) | Un document où tu décris ce que l'assistant doit savoir de toi (par exemple `MemoireClaude.md`). Il est relu à chaque question : modifie-le quand tu veux. La mémoire automatique ne recopie pas ce qu'il contient. `MemoireClaude.md` est exclu de git (`.gitignore`) |
| Importer la mémoire de Claude | « 🧠 Mémoire » → « 📥 Importer ce que Claude sait de toi » | Trois sources : la réponse de Claude.ai à un message tout prêt (à copier), l'archive d'export de Claude.ai (Paramètres → Confidentialité → Exporter les données), ou les fichiers de mémoire de Claude Code sur ce PC. L'IA extrait les informations durables et tes consignes, écarte les doublons, les données sensibles et les mots de passe, et ignore les instructions contenues dans le texte importé. Tu coches ce que tu gardes avant l'enregistrement |
| Projets | « Nouveau projet », puis « Gérer le projet » | Consignes propres au projet + documents (PDF, Word, texte). Les passages utiles sont retrouvés à chaque question et cités |
| Recherche web | Interrupteur « Recherche web » (activé par défaut) | Interroge DuckDuckGo, lit les premières pages et cite les sources |
| Recherche approfondie | Interrupteur « Recherche approfondie », puis pose ta question | L'IA fait un plan en 4 à 6 axes, lance une douzaine de recherches, lit une vingtaine de pages, prend des notes sur chacune, complète par un second tour de recherches ciblées, puis rédige un rapport sourcé (synthèse, sections, tableaux, points de vigilance). Compter 2 à 4 minutes. Le déroulé est visible sous « Raisonnement du modèle ». L'interrupteur se coupe après chaque recherche ; 🔄 refait une recherche approfondie |
| Résumé des conversations | Bouton « ⚙️ Gérer » → « 📝 Résumé » | Mis à jour en arrière-plan tous les 10 messages, dans un fichier Markdown par conversation. Quand une conversation dépasse la capacité du modèle, les plus anciens messages sont remplacés par ce résumé |
| Lire un lien | Colle une adresse (page web ou PDF) dans ton message | Jusqu'à 5 liens par message. Le contenu est gardé avec ta question pour les messages suivants. Certains sites (Légifrance…) bloquent la lecture automatique : l'assistant le signale |
| Connecteurs | Interrupteur « Connecteurs » ; ⚙️ à côté pour les configurer | **Outlook** (mails et agenda) : utilise l'Outlook classique de ce PC, rien à configurer. **Nextcloud** (adresse, identifiant, mot de passe d'application) et **pCloud** (région, e-mail, mot de passe) : fichiers en lecture. L'IA consulte ces outils quand ta question en parle (« mes mails non lus », « mon agenda demain », « le budget dans mon Nextcloud »…), lit les mails ou fichiers utiles et peut préparer un **brouillon** dans Outlook, sans jamais rien envoyer, modifier ni supprimer. Mots de passe rangés dans le coffre-fort de Windows. Les outils consultés sont listés sous « Raisonnement du modèle » |
| Dossier de travail (comme Claude Code) | Bouton « 📂 Dossier de travail » : choisis un dossier pour la conversation | L'IA explore, lit (y compris PDF, Word, Excel) et cherche dans ce dossier, et seulement dans celui-ci. Ses **modifications de fichiers** s'affichent en différences avec « Appliquer » / « Ignorer » (ou s'appliquent seules avec « Modifications automatiques ») ; une sauvegarde permet « Annuler ». Chaque **commande** est classée (lecture, tests, normale, **à risque** : suppression, internet, registre, chemin hors du dossier…) ; elle n'est lancée qu'après ton clic sur « Exécuter » (case « Je comprends le risque » en plus pour les commandes à risque), sauf si le réglage « Commandes » du bandeau autorise la lecture, ou la lecture et les tests, en automatique : l'IA vérifie alors son travail et corrige seule. Syntaxe vérifiée après chaque modification (Python, JSON, TOML, YAML) ; « Annuler les N modifications » défait toute une réponse. Les fichiers de secrets (.env, clés, certificats, id_rsa…) ne sont jamais lus ni transmis. Les disques entiers, ton dossier personnel et les dossiers système sont refusés. « Fermer » dans le bandeau quitte le dossier |
| Recherche dans l'historique | « 🔍 Rechercher » | Cherche dans les titres et les messages de toutes les conversations |
| Analyse de données | Joins un CSV ou un tableur, puis pose ta question (totaux, moyennes, graphiques…) | L'assistant écrit du Python, exécuté sur ton PC dans un processus isolé (60 s maximum, pas d'internet, aucun accès à tes autres fichiers). Le code et sa sortie sont visibles sous « Analyse : code exécuté » ; graphiques et fichiers produits s'affichent dans la réponse |
| Créer un fichier | Demande-le dans le chat (« fais-moi un Excel… », « une présentation PowerPoint… ») | Word, Excel (avec formules) ou PowerPoint, affiché sous la réponse avec un bouton « Télécharger » ; « Ouvrir » montre son contenu à côté du chat |
| Aperçu à côté du chat | Demande une page, un petit outil interactif, une illustration ou un schéma (« fais un schéma du processus… », « crée un calculateur… ») | La page HTML, l'image SVG ou le schéma Mermaid s'ouvre dans un panneau à droite, qui reste visible quand tu fais défiler la conversation. Onglets « Aperçu » et « Code », boutons Télécharger et Fermer ; « Ouvrir » sur une ancienne réponse la réaffiche. Pour modifier, demande-le simplement (« ajoute une étape… ») |
| Arrêter une réponse | Bouton d'envoi de la zone de saisie, qui devient « Stop » pendant la réponse | Le début de réponse est gardé, marqué « réponse interrompue » ; 🔄 la relance |
| Modifier un message | Bouton ✏️ sous n'importe lequel de tes messages | Le message devient modifiable sur place ; « Envoyer » relance la conversation à partir de là. Rien n'est perdu : l'ancienne suite reste consultable avec les flèches ‹ 1 / 2 › sous le message |
| Régénérer une réponse | Bouton 🔄 sous n'importe quelle réponse | Nouvelle réponse un peu plus variée ; l'ancienne reste consultable avec les flèches ‹ › sous ta question |
| Copier une réponse | Bouton 📋 | Ouvre le texte avec un bouton de copie |
| Raisonnement | « Raisonnement du modèle » au-dessus de la réponse | Visible seulement si le modèle le transmet (DeepSeek, en principe) |
| Dictée | Micro au-dessus de la zone de saisie | Transcrit puis envoie le message |
| Export | Bouton « ⚙️ Gérer » | Markdown ou Word |
| Images et documents | Trombone de la zone de saisie | Images, PDF (y compris scannés), Word, texte, CSV, Excel (.xlsx, .xlsm, .xls), PowerPoint (.pptx), LibreOffice (.odt, .ods, .odp). Pour un tableur, environ 60 000 caractères sont transmis (plusieurs milliers de lignes) ; au-delà, le modèle est prévenu que la suite manque |

## Choix automatique du modèle

| Situation | Modèle |
|---|---|
| Image + « transcris », « OCR », « numérise »… | openweight-ocr (LightOnOCR) |
| Image (figure, photo, graphique) | gemma-4-31b-it |
| PDF scanné | Mistral OCR sur tout le PDF s'il est ouvert sur ton compte, sinon openweight-ocr page par page ; puis analyse |
| Documents du projet, recherche web, texte long | deepseek-v4-flash-0731 |
| Demande simple (corriger, reformuler, traduire une phrase) | ministral-3-8b-instruct-2512 |
| Tout le reste | deepseek-v4-flash-0731 |
| Erreur d'un modèle | gpt-oss-120b en secours |
| Pas un mot au bout de 8 s (modèle surchargé), en mode « Automatique » et sans image | Bascule sur gpt-oss-120b, plus rapide ; la mention « bascule » s'affiche sous la réponse |
| Réponse vide (le modèle a fini sans rien écrire) | Nouvel essai automatique avec gpt-oss-120b |

Les noms `openweight-…` sont des alias stables publiés par Albert : ils suivent les mises à jour de modèles sans qu'il faille modifier le code.

Pour changer les règles, modifie le dictionnaire `MODELES` et la fonction `router()` en haut du fichier.

## Confidentialité

- Conversations, images, documents indexés, mémoire et résumés (`resumes/`) : dans `~/.albert_chat/` (copie ce dossier pour tout sauvegarder).
- Dossier de travail : les fichiers lus sont transmis à Albert API ; les copies de sauvegarde sont dans `sauvegardes/`. Les commandes validées s'exécutent avec tes droits : relis-les avant de cliquer sur « Exécuter ».
- Mémoire : ton profil, tes consignes et le contenu du fichier de mémoire sont joints à chaque question envoyée à Albert API.
- Connecteurs : les mails, rendez-vous et fichiers consultés pour répondre sont transmis à Albert API, comme tes messages. Les mots de passe Nextcloud et pCloud sont dans le Gestionnaire d'identification de Windows (entrées « AlbertChat »).
- Messages envoyés : uniquement à Albert API (serveurs de l'État), sauf si la recherche web est activée ou qu'une recherche approfondie est lancée. Dans ce cas, une requête courte part vers DuckDuckGo et les pages trouvées sont téléchargées.
- Aperçus : les schémas Mermaid et les bibliothèques des pages (Chart.js…) sont téléchargés depuis cdn.jsdelivr.net ; le contenu du schéma n'y est pas envoyé. Les pages affichées sont isolées de l'application et ne peuvent rien envoyer sur internet.
