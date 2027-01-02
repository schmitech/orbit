<div align="center">
  <a href="https://orbit.schmitech.ca/?utm_source=github&utm_medium=readme&utm_campaign=try_orbit&utm_content=logo">
    <img src="https://github.com/user-attachments/assets/565d48af-1dc5-49cb-a1d4-77f4e696662c" alt="ORBIT" width="160" />
  </a>

  # ORBIT

  <p><a href="README.md" lang="en">English</a> · <a href="README.zh-CN.md" lang="zh-CN">简体中文</a> · <a href="README.es.md" lang="es">Español</a> · <strong>Français</strong> · <a href="README.ja.md" lang="ja">日本語</a> · <a href="README.de.md" lang="de">Deutsch</a> · <a href="README.pt-BR.md" lang="pt-BR">Português (Brasil)</a> · <a href="README.ko.md" lang="ko">한국어</a></p>

  **Open Retrieval-Based Inference Toolkit**

  **Interrogez vos bases de données, vos documents et vos API depuis un seul point d’accès compatible avec OpenAI.**
  ORBIT est une passerelle d’IA auto-hébergée pour la génération augmentée par la recherche (RAG), les agents et les requêtes en langage naturel. Elle fonctionne avec des modèles locaux ou distants.

  <p>
    <a href="#démarrage-rapide">Démarrage rapide</a>
    &nbsp;·&nbsp;
    <a href="#cas-dusage">Cas d’usage</a>
    &nbsp;·&nbsp;
    <a href="#autres-démonstrations">Autres démonstrations</a>
    &nbsp;·&nbsp;
    <a href="docs/">Documentation en anglais</a>
  </p>
</div>

<p align="center">
  <a href="https://github.com/schmitech/orbit/stargazers"><img src="https://img.shields.io/github/stars/schmitech/orbit?style=social" alt="Étoiles sur GitHub" /></a>
  <a href="https://github.com/schmitech/orbit/releases/latest"><img src="https://img.shields.io/github/v/release/schmitech/orbit?label=release" alt="Dernière version" /></a>
  <a href="https://opensource.org/licenses/Apache-2.0"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Licence Apache 2.0" /></a>
  <a href="https://deepwiki.com/schmitech/orbit"><img src="https://img.shields.io/badge/Ask-DeepWiki-0077B5" alt="Interroger DeepWiki sur le code d’ORBIT" /></a>
</p>

<br/>

<p align="center">
  <strong>Console d’administration d’ORBIT</strong>
  <br />
  <img width="700" alt="Console ORBIT avec suivi des ressources, clés API, utilisateurs, journaux d’audit et outils MCP" src="https://github.com/user-attachments/assets/9d56a174-fbf1-4caa-887b-691c4f1b07a7" />
  <br />
  <sub>Dès la mise en production, suivez les ressources et gérez les clés API, les utilisateurs, les journaux d’audit et les outils MCP dans une seule interface, sans abonnement payant.</sub>
  <br />
</p>

<p align="center">
  ⭐ Vous aimez ORBIT ? <strong><a href="https://github.com/schmitech/orbit">Ajoutez une étoile sur GitHub</a></strong>.<br />
  Votre étoile aide d’autres développeurs à découvrir ORBIT et témoigne de votre soutien aux personnes qui maintiennent le projet.
</p>

## Autres démonstrations

<details>
<summary><strong>Découvrez les démonstrations sur les données, les documents, les modèles multiples, MCP et la prise de décision</strong></summary>

<br/>

<p align="center">
  <strong>Dialoguez avec vos données</strong>
  <br />
  <img width="700" alt="ORBIT répond aux questions et analyse les données des sources connectées" src="https://github.com/user-attachments/assets/1f6f7cdd-992f-4ba0-93f0-030cfc9fff65" />
  <br />
  <sub>Posez vos questions en langage naturel pour explorer vos données, repérer les tendances et en tirer des enseignements.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Interrogez vos documents et vos images</strong>
  <br />
  <img width="700" alt="L’agent multimodal d’ORBIT répond aux questions sur les documents et les images importés" src="https://github.com/user-attachments/assets/8526017b-756c-420d-b880-8ebe1a5dd33e" />
  <br />
  <sub>Importez vos fichiers et posez vos questions en langage naturel pour trouver des réponses dans vos documents et vos images.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Comparez les réponses de plusieurs modèles en parallèle</strong>
  <br />
  <img width="700" alt="ORBIT interroge plusieurs modèles et sources de données en parallèle, croise les résultats et génère du contenu" src="https://github.com/user-attachments/assets/54c79988-e8ae-4990-824e-208d365d6bab" />
  <br />
  <sub>Interrogez plusieurs modèles et sources de données en parallèle. Croisez les résultats pour en tirer des conclusions et produire du contenu. Cette démonstration de <a href="docs/tutorial/customer-360-cross-adapter.md">Customer 360</a> associe plusieurs adaptateurs, modèles et compétences.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Connectez vos agents aux outils MCP</strong>
  <br />
  <img width="700" alt="Appel d’outils MCP" src="https://github.com/user-attachments/assets/2e3ea9a0-d0fa-4592-a8fd-7a210fccfdc5" />
  <br />
  <sub>Centralisez la configuration des serveurs MCP, puis appelez leurs outils depuis votre client ORBIT.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Prise de décision en temps réel avec l’IA</strong>
  <br />
  <img width="700" alt="ORBIT choisit la voie dans le jeu de conduite Decision Car Simulation" src="https://github.com/user-attachments/assets/cc4d9839-263b-4632-b0a2-770b90121e57" />
  <br />
  <sub>À partir du contexte, obtenez rapidement des décisions structurées avec leurs probabilités pour acheminer les requêtes, trier les tickets et modérer les contenus.</sub>
  <br />
</p>

</details>

## Démarrage rapide

<!-- **[Try the ORBIT Sandbox →](https://orbit.schmitech.ca/)** The quickest way to see what ORBIT can do: explore interactive demos in your browser, with no installation or account required. -->

Une fois Docker lancé, démarrez ORBIT avec le modèle local fourni. Aucune clé API n’est nécessaire.

```bash
docker pull schmitech/orbit-ollama:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-ollama:latest
```

Au premier démarrage, le téléchargement des modèles peut prendre quelques minutes. Suivez la progression avec `docker logs -f orbit`.

Ouvrez [OrbitChat](http://localhost:5173) pour discuter ou importer un document. Vous pouvez aussi appeler ORBIT avec le SDK officiel d’OpenAI (`pip install openai`).

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # La session est liée à la clé API utilisée pour la créer. Si vous changez de clé, utilisez un nouvel ID.
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",
    messages=[{"role": "user", "content": "Dis bonjour en une phrase."}],
)
print(response.choices[0].message.content)
```

Ensuite, [connectez vos propres données](docs/tutorial/connecting-your-own-data.md).

### Autres modes de lancement

<details>
<summary><strong>Utiliser llama.cpp, OpenAI, Gemini, OpenRouter ou Cohere avec Docker</strong></summary>

Chaque image prête à l’emploi comprend le serveur ORBIT, l’interface web OrbitChat et la possibilité d’interroger des fichiers PDF, Word, Excel, des images et des fichiers Markdown. Choisissez **une seule** variante.

| Variante | Image | Prérequis |
| :--- | :--- | :--- |
| **Ollama** | `schmitech/orbit-ollama:latest` | Inférence locale avec Ollama intégré, sans clé API. |
| **llama.cpp (CPU)** | `schmitech/orbit-llamacpp:latest` | Inférence locale avec llama.cpp intégré, sans clé API. |
| **llama.cpp (NVIDIA GPU)** | `orbit-llamacpp-cuda`, pas encore publiée | [Construisez l’image](docker/FLAVOR_IMAGES_PLAYBOOK.md#the-cuda-image). Il vous faut un GPU NVIDIA et NVIDIA Container Toolkit. |
| **OpenAI** | `schmitech/orbit-openai:latest` | Exportez `OPENAI_API_KEY` dans votre terminal. |
| **Gemini** | `schmitech/orbit-gemini:latest` | Exportez `GOOGLE_API_KEY` dans votre terminal. |
| **OpenRouter** | `schmitech/orbit-openrouter:latest` | Exportez `OPENROUTER_API_KEY` dans votre terminal. Des modèles gratuits sont disponibles. |
| **Cohere** | `schmitech/orbit-cohere:latest` | Exportez `COHERE_API_KEY` dans votre terminal. |

Seule la balise `:latest` est publiée pour que chaque téléchargement inclue les derniers correctifs de sécurité.

Les variantes cloud lisent la clé API dans l’environnement de votre terminal. Remplacez la valeur d’exemple de la ligne `export` par votre clé et conservez le **nom** de la variable après `-e`. Avec `-e sk-...`, le conteneur s’arrête et affiche `requires OPENAI_API_KEY to be set`. Dans ce cas, exécutez `docker rm -f orbit` avant de réessayer.

**llama.cpp (CPU)**

```bash
docker pull schmitech/orbit-llamacpp:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-llamacpp:latest
```

Au premier démarrage, ORBIT télécharge environ 4,2 Go de modèles. Il utilise Gemma 4 E2B pour les conversations et les images, et `nomic-embed-text` pour la recherche documentaire. Pour utiliser un autre modèle GGUF, ajoutez `-e LLAMACPP_MODEL_URL=<URL du fichier .gguf>` et `-e LLAMACPP_MMPROJ_URL=<URL>` pour son fichier de vision. Si le modèle n’en a pas, utilisez `-e LLAMACPP_MMPROJ_URL=`.

**OpenAI**

```bash
export OPENAI_API_KEY="your-api-key"
docker pull schmitech/orbit-openai:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -e OPENAI_API_KEY \
  -v orbit-data:/orbit/data \
  schmitech/orbit-openai:latest
```

**Gemini**

```bash
export GOOGLE_API_KEY="your-api-key"
docker pull schmitech/orbit-gemini:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -e GOOGLE_API_KEY \
  -v orbit-data:/orbit/data \
  schmitech/orbit-gemini:latest
```

**OpenRouter**

```bash
export OPENROUTER_API_KEY="your-api-key"
docker pull schmitech/orbit-openrouter:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -e OPENROUTER_API_KEY \
  -v orbit-data:/orbit/data \
  schmitech/orbit-openrouter:latest
```

**Cohere**

```bash
export COHERE_API_KEY="your-api-key"
docker pull schmitech/orbit-cohere:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -e COHERE_API_KEY \
  -v orbit-data:/orbit/data \
  schmitech/orbit-cohere:latest
```

Si vous avez déjà lancé une autre variante, supprimez d’abord son conteneur avec `docker rm -f orbit`. Vos données restent dans le volume `orbit-data`.

Une fois le démarrage terminé, ouvrez [OrbitChat](http://localhost:5173) pour discuter ou importer un document. L’API est disponible sur [http://localhost:3000](http://localhost:3000). Pour interroger des documents, utilisez la clé API `multimodal` fournie avec l’adaptateur.

Pour accéder à la [console d’administration](http://localhost:3000/admin), retrouvez les identifiants générés dans les journaux du conteneur avec `docker logs orbit | grep -A3 "one-time admin password"`.

Suivez le démarrage avec `docker logs -f orbit`. Les données sont conservées dans `orbit-data`. Les variantes Ollama et llama.cpp enregistrent aussi les modèles téléchargés dans `orbit-models`.

Consultez le [guide Docker](docker/README.md#flavor-images-recommended-pull-and-run) pour en savoir plus.

</details>

<details>
<summary><strong>Accéder à la console d’administration avec Docker</strong></summary>

Pour accéder à la [console d’administration](http://localhost:3000/admin), récupérez dans les journaux du conteneur le mot de passe administrateur généré une seule fois par déploiement. Il n’est pas inclus dans l’image.

```bash
docker logs orbit | grep -A3 "one-time admin password"
```

Repérez un message de ce type.

```text
Generated a one-time admin password for this deployment (not stored anywhere else):
  username: admin
  password: <generated password>
```

Conservez le mot de passe. La suppression du conteneur efface ses journaux, mais le compte administrateur reste dans le volume `orbit-data`.

</details>

<details>
<summary><strong>Exécuter ORBIT en local sans Docker</strong></summary>

**Prérequis**. Il vous faut Python 3.12 ou une version ultérieure, une connexion Internet pour les téléchargements et une instance d’[Ollama](https://ollama.com/) en cours d’exécution. Au besoin, lancez `ollama serve` dans un autre terminal. Sous Windows, suivez le [guide d’installation](install/windows.md).

```bash
curl -LO https://github.com/schmitech/orbit/releases/download/v2.5.6/orbit-2.5.6.tar.gz
tar -xzf orbit-2.5.6.tar.gz && cd orbit-2.5.6
./install/setup.sh --profile default

ollama pull gemma4:e2b
# Nécessaire pour les adaptateurs de fichiers et les adaptateurs multimodaux
ollama pull nomic-embed-text

./bin/orbit.sh start
./bin/orbit.sh status
```

Ouvrez la [console d’administration](http://localhost:3000/admin) et connectez-vous avec l’identifiant `admin` et le mot de passe `ChangeMe!2026`.

### Envoyer votre premier message

Pour un premier test, utilisez la clé `default-key` préconfigurée pour l’adaptateur `simple-chat`.

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: default-key' \
  -H 'X-Session-ID: readme-smoke-test' \
  -d '{
    "messages": [
      {"role": "user", "content": "Dis bonjour en une phrase."}
    ],
    "stream": false
  }'
```

Vous pouvez aussi utiliser le SDK d’OpenAI (`pip install openai`).

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # La session est liée à la clé API utilisée pour la créer. Si vous changez de clé, utilisez un nouvel ID.
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",  # nom de l’adaptateur ORBIT. Chaque adaptateur peut remplacer le modèle d’IA par défaut.
    messages=[{"role": "user", "content": "Dis bonjour en une phrase."}],
)
print(response.choices[0].message.content)
```

Suivez le tutoriel [Votre première conversation](docs/tutorial/first-chat.md) pour créer une clé API. Pour les conteneurs, consultez le [guide de démarrage rapide avec Docker](docker/README.md#flavor-images-recommended-pull-and-run).

</details>

<details>
<summary><strong>Configurer les modèles et les sources de données</strong></summary>

La configuration par défaut utilise Ollama avec le profil `gemma4-e2b-cpu`, qui correspond au modèle `gemma4:e2b`.

- **Paramètres du serveur** dans [`config/config.yaml`](config/config.yaml).
- **Fournisseurs**. Activez un fournisseur dans [`config/inference.yaml`](config/inference.yaml), renseignez ses identifiants dans `.env` et sélectionnez-le pour tout le système ou par adaptateur.
- **Profils Ollama** dans [`config/ollama.yaml`](config/ollama.yaml).
- **Données et outils**. Configurez les adaptateurs dans [`config/adapters.yaml`](config/adapters.yaml) et [`config/adapters/`](config/adapters/). Commencez par le [guide des adaptateurs](docs/adapters/adapters.md) ou les [modèles d’intention](examples/intent-templates/).

Consultez [Avant de commencer](docs/tutorial/before-you-start.md) pour vérifier l’installation, configurer la recherche dans les fichiers et gérer les clés API.

</details>

<details>
<summary><strong>Discuter depuis un terminal ou un navigateur</strong></summary>

Utilisez [orbit-cli](clients/orbit-cli/) dans un terminal avec Node.js 20 ou une version ultérieure.

```bash
npm install -g @schmitech/orbit-cli@latest
orbit-chat --url http://localhost:3000 --key default-key
```

Vous pouvez aussi lancer [OrbitChat](clients/orbitchat/) dans votre navigateur.

```bash
npm install -g orbitchat@latest

cat > orbitchat.yaml <<'EOF'
agentMode:
  mode: "single"
  defaultAdapterId: "simple-chat"
adapters:
  - id: "simple-chat"
EOF

ORBIT_ADAPTER_KEYS='{"simple-chat":"default-key"}' orbitchat --config orbitchat.yaml --open
```

OrbitChat s’ouvre sur [http://localhost:5173](http://localhost:5173). Consultez l’[exemple de configuration](clients/orbitchat/orbitchat.yaml.example) pour découvrir les autres options.

</details>

## Pourquoi choisir ORBIT

ORBIT réunit une passerelle d’IA, un moteur de recherche et un environnement d’exécution pour agents dans un seul projet sous licence Apache 2.0. Toutes les fonctionnalités sont accessibles gratuitement.

| Fonctionnalité | Ce que vous pouvez faire |
| :--- | :--- |
| **Accès à vos données** | Interrogez des fichiers, des bases SQL et NoSQL, des bases vectorielles et des API via des adaptateurs configurés en YAML. Combinez recherche hybride et reclassement des résultats. Les adaptateurs SQL et HTTP acceptent aussi les questions de suivi. |
| **Choix des modèles** | Accédez à des modèles locaux ou distants via une API compatible avec OpenAI, avec des fournisseurs de secours. La [sélection automatique des modèles](docs/adapters/auto-model-selection.md) peut confier les requêtes simples à un modèle plus rapide ou moins cher et les plus complexes à un modèle plus performant. |
| **Agents capables d’agir** | Connectez des [outils MCP](docs/tutorial/mcp-tool-calling.md), y compris ceux de [serveurs exigeant une connexion OAuth](docs/adapters/mcp-agent.md). Orientez les requêtes vers des compétences spécialisées et coordonnez les agents via A2A ou par messagerie asynchrone. |
| **Interactions multimodales** | Traitez des documents et des images, créez des applications vocales et générez des images, du son et des vidéos. |
| **Chat personnalisé** | Créez des applications avec le [client TypeScript/JavaScript](clients/node-api/). Il prend en charge les réponses en continu, l’envoi de fichiers, l’historique des conversations, l’autocomplétion et les avis des utilisateurs. |
| **Décisions en temps réel** | Obtenez des choix structurés, des réponses par oui ou non et des scores assortis de probabilités pour acheminer les requêtes, trier les tickets et modérer les contenus. |
| **Votre infrastructure** | Hébergez ORBIT sur site ou dans un cloud privé. Avec des modèles locaux, vous pouvez aussi le déployer sur un réseau physiquement isolé. |
| **Maîtrise des dépenses** | Fixez des budgets quotidiens, hebdomadaires ou mensuels pour tout le système ou par modèle, utilisateur ou clé API. Recevez une [alerte par webhook signé](docs/token-usage-and-cost-tracking.md#cost-alerts) en cas de dépassement d’un seuil. |
| **Sécurité et exploitation** | Profitez de l’authentification unique (SSO), du contrôle d’accès par rôle, de la détection des données personnelles, de la modération, des quotas, des journaux d’audit et des estimations de coûts. Une console facilite la gestion quotidienne. |

ORBIT stocke ses données internes (utilisateurs, clés API, consignes, historique des conversations et journaux d’audit) dans **SQLite** (par défaut), **PostgreSQL** ou **MongoDB**. Choisissez le moteur via `internal_services.backend.type` dans [`config/config.yaml`](config/config.yaml). Consultez les schémas [SQLite](docs/sqlite-schema.md) et [PostgreSQL](docs/postgres-schema.md).

Découvrez [à qui s’adresse ORBIT](docs/ORBIT_AUDIENCE_MATRIX.md) selon le type d’organisation, ses besoins, les fonctionnalités adaptées et les pistes de projets pilotes.

## Nouveautés

**Décembre 2026**

- [Budgets et alertes de dépenses](docs/token-usage-and-cost-tracking.md#cost-alerts). Fixez des budgets quotidiens, hebdomadaires ou mensuels pour tout le système ou par fournisseur, modèle, adaptateur, utilisateur ou clé API. Un webhook signé vous avertit en cas de dépassement du seuil.
- [Coûts par utilisateur](docs/token-usage-and-cost-tracking.md). Filtrez l’onglet Costs de la console par utilisateur pour voir les modèles utilisés, les dépenses quotidiennes et le total.
- Activez le [réglage de l’effort de raisonnement par requête](docs/adapters/adapter-configuration.md#client-selectable-thinking-effort) pour permettre aux clients de choisir parmi les niveaux autorisés par l’administrateur.
- Correctifs de sécurité pour les rôles, les sessions, l’authentification à deux facteurs, les clés API et les adaptateurs.
- Le serveur et le client MCP d’ORBIT prennent en charge MCP 2026-07-28 et restent compatibles avec les versions antérieures.

**Novembre 2026**

- Nouvelles [stratégies de découpage des documents](docs/roadmap/chunking/chunking-strategies.md). Le découpage hiérarchique ajoute le contexte de chaque extrait trouvé. Le découpage qui privilégie les phrases convient aux textes longs.
- Les [modèles de décision Laya](docs/adapters/decision-models.md) s’exécutent dans ORBIT sans service externe.

Retrouvez toutes les versions dans le [journal des modifications](CHANGELOG.md).

## Cas d’usage

ORBIT répond notamment aux besoins suivants.

- Interroger des bases SQL et NoSQL, des documents et des API en langage naturel depuis un même point d’accès.
- Utiliser votre propre infrastructure, y compris sur un réseau isolé avec des modèles locaux.
- Bénéficier du SSO, du contrôle d’accès par rôle et des journaux d’audit sans abonnement payant.

Consultez le [tableau complet des fonctionnalités](docs/ORBIT_CAPABILITY_MATRIX.md). Vous utilisez déjà Open WebUI ? [Connectez-le à ORBIT](docs/openwebui/openwebui-integration.md).

## Autres ressources

| Objectif | Ressources en anglais |
| :--- | :--- |
| **Découvrir ORBIT** | [Tutoriel](docs/tutorial.md) · [Première conversation](docs/tutorial/first-chat.md) · [API HTTP](docs/tutorial/http-apis.md) |
| **Connecter des données privées** | [Fichiers](docs/adapters/file-adapter-guide.md) · [Bases vectorielles](docs/vector-stores/vector_store_integration_guide.md) · [SQL](docs/sql-retriever-architecture.md) · [Modèles d’intention](examples/intent-templates/) · [Présentation des adaptateurs](docs/adapters/adapters.md) |
| **Créer des agents** | [Outils MCP](docs/tutorial/mcp-tool-calling.md) · [Sélection automatique des compétences](docs/tutorial/auto-skill-routing.md) · [A2A](docs/a2a-protocol.md) · [Création d’adaptateurs](docs/adapters/adapter-creation.md) |
| **Prendre des décisions en temps réel** | [Modèles de décision](docs/adapters/decision-models.md) · [Sélection automatique des modèles](docs/adapters/auto-model-selection.md) · [Démonstration de Triage Rush](examples/triage-rush-game/) · [Sentiment Pulse](examples/sentiment-pulse/) |
| **Déployer en production** | [Authentification](docs/authentication.md) · [Suivi des coûts](docs/token-usage-and-cost-tracking.md) · [Limitation du débit](docs/rate-limiting-architecture.md) · [Tolérance aux pannes](docs/fault-tolerance/fault-tolerance-architecture.md) |
| **Utiliser un client** | [OrbitChat](clients/orbitchat/) · [Voix en temps réel](clients/realtime-voice/) · [SDK Node.js](clients/node-api/) · [Exemple d’API en Python](examples/openai-compatible-api/chat_completions.py) |

Pour comprendre le fonctionnement d’ORBIT, demandez à [DeepWiki](https://deepwiki.com/schmitech/orbit) « Comment une requête de chat passe-t-elle de l’API à un adaptateur de recherche ? » Vous pouvez ensuite approfondir vos questions sur le code. L’[index de la documentation](docs/README.md) regroupe les instructions d’installation et les guides d’architecture.

## Contribuer

Les contributions sont les bienvenues, qu’il s’agisse de nouveaux modules de recherche, d’intégrations de fournisseurs, de guides de déploiement, de tests, de correctifs ou de documentation. Lisez [CONTRIBUTING.md](CONTRIBUTING.md), puis [ouvrez un ticket](https://github.com/schmitech/orbit/issues) ou [lancez une discussion](https://github.com/schmitech/orbit/discussions).

[Remsy Schmilinsky](https://www.linkedin.com/in/remsy/) assure la maintenance du projet.

## Licence

ORBIT est distribué sous [licence Apache 2.0](LICENSE).
