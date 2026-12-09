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
| Mémoire | « 🧠 Mémoire et consignes » | Profil et consignes ajoutés à chaque conversation. Écrire « souviens-toi que… » dans le chat l'ajoute aussi au profil |
| Projets | « Nouveau projet », puis « Gérer le projet » | Consignes propres au projet + documents (PDF, Word, texte). Les passages utiles sont retrouvés à chaque question et cités |
| Recherche web | Interrupteur « Recherche web » (activé par défaut) | Interroge DuckDuckGo, lit les premières pages et cite les sources |
| Résumé des conversations | « Cette conversation » → « 📝 Résumé » | Mis à jour en arrière-plan tous les 10 messages, dans un fichier Markdown par conversation. Quand une conversation dépasse la capacité du modèle, les plus anciens messages sont remplacés par ce résumé |
| Recherche dans l'historique | « 🔍 Rechercher » | Cherche dans les titres et les messages de toutes les conversations |
| Régénérer / modifier | Boutons 🔄 et ✏️ sous la dernière réponse | — |
| Copier une réponse | Bouton 📋 | Ouvre le texte avec un bouton de copie |
| Raisonnement | « Raisonnement du modèle » au-dessus de la réponse | Visible seulement si le modèle le transmet (DeepSeek, en principe) |
| Dictée | Micro au-dessus de la zone de saisie | Transcrit puis envoie le message |
| Export | « Cette conversation » | Markdown ou Word |
| Images et documents | Trombone de la zone de saisie | Images, PDF (y compris scannés), Word, texte, CSV |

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

Les noms `openweight-…` sont des alias stables publiés par Albert : ils suivent les mises à jour de modèles sans qu'il faille modifier le code.

Pour changer les règles, modifie le dictionnaire `MODELES` et la fonction `router()` en haut du fichier.

## Confidentialité

- Conversations, images, documents indexés, mémoire et résumés (`resumes/`) : dans `~/.albert_chat/` (copie ce dossier pour tout sauvegarder).
- Messages envoyés : uniquement à Albert API (serveurs de l'État), sauf si la recherche web est activée. Dans ce cas, une requête courte part vers DuckDuckGo et les pages trouvées sont téléchargées.
