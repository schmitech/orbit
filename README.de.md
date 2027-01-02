<div align="center">
  <a href="https://orbit.schmitech.ca/?utm_source=github&utm_medium=readme&utm_campaign=try_orbit&utm_content=logo">
    <img src="https://github.com/user-attachments/assets/565d48af-1dc5-49cb-a1d4-77f4e696662c" alt="ORBIT" width="160" />
  </a>

  # ORBIT

  <p><a href="README.md" lang="en">English</a> · <a href="README.zh-CN.md" lang="zh-CN">简体中文</a> · <a href="README.es.md" lang="es">Español</a> · <a href="README.fr.md" lang="fr">Français</a> · <a href="README.ja.md" lang="ja">日本語</a> · <strong>Deutsch</strong> · <a href="README.pt-BR.md" lang="pt-BR">Português (Brasil)</a> · <a href="README.ko.md" lang="ko">한국어</a></p>

  **Open Retrieval-Based Inference Toolkit**

  **Stelle über einen einzigen OpenAI-kompatiblen Endpunkt Fragen zu Daten aus Datenbanken, Dokumenten und APIs.**
  ORBIT ist ein selbst gehostetes KI-Gateway für Retrieval-Augmented Generation (RAG), KI-Agenten und Datenabfragen in natürlicher Sprache. Es unterstützt lokale und gehostete Modelle.

  <p>
    <a href="#schnellstart">Schnellstart</a>
    &nbsp;·&nbsp;
    <a href="#einsatzbereiche">Einsatzbereiche</a>
    &nbsp;·&nbsp;
    <a href="#weitere-demos">Weitere Demos</a>
    &nbsp;·&nbsp;
    <a href="docs/">Dokumentation (Englisch)</a>
  </p>
</div>

<p align="center">
  <a href="https://github.com/schmitech/orbit/stargazers"><img src="https://img.shields.io/github/stars/schmitech/orbit?style=social" alt="Sterne auf GitHub" /></a>
  <a href="https://github.com/schmitech/orbit/releases/latest"><img src="https://img.shields.io/github/v/release/schmitech/orbit?label=release" alt="Neueste Version" /></a>
  <a href="https://opensource.org/licenses/Apache-2.0"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache-2.0-Lizenz" /></a>
  <a href="https://deepwiki.com/schmitech/orbit"><img src="https://img.shields.io/badge/Ask-DeepWiki-0077B5" alt="DeepWiki zum Quellcode von ORBIT befragen" /></a>
</p>

<br/>

<p align="center">
  <strong>ORBIT-Verwaltungskonsole</strong>
  <br />
  <img width="700" alt="ORBIT-Verwaltungskonsole mit Ressourcenüberwachung, API-Schlüsseln, Benutzern, Auditprotokollen und MCP-Tools" src="https://github.com/user-attachments/assets/9d56a174-fbf1-4caa-887b-691c4f1b07a7" />
  <br />
  <sub>Von Anfang an für den Produktivbetrieb ausgelegt. Überwache Ressourcen und verwalte API-Schlüssel, Benutzer, Auditprotokolle und MCP-Tools in einer Oberfläche. Alle Funktionen sind kostenlos.</sub>
  <br />
</p>

<p align="center">
  ⭐ Dir gefällt ORBIT? <strong><a href="https://github.com/schmitech/orbit">Gib ORBIT auf GitHub einen Stern</a></strong>.<br />
  Dein Stern hilft anderen, ORBIT zu entdecken, und zeigt dem Projektteam, dass du seine Arbeit schätzt.
</p>

## Weitere Demos

<details>
<summary><strong>Demos zu Daten, Dokumenten, mehreren Modellen, MCP und Entscheidungen ansehen</strong></summary>

<br/>

<p align="center">
  <strong>Mit deinen Daten chatten</strong>
  <br />
  <img width="700" alt="ORBIT analysiert Daten aus angebundenen Quellen und beantwortet Fragen" src="https://github.com/user-attachments/assets/1f6f7cdd-992f-4ba0-93f0-030cfc9fff65" />
  <br />
  <sub>Stelle Fragen in Alltagssprache, um deine Daten zu erkunden, Trends zu erkennen und neue Erkenntnisse zu gewinnen.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Fragen zu Dokumenten und Bildern stellen</strong>
  <br />
  <img width="700" alt="Ein multimodaler ORBIT-Agent beantwortet Fragen zu hochgeladenen Dokumenten und Bildern" src="https://github.com/user-attachments/assets/8526017b-756c-420d-b880-8ebe1a5dd33e" />
  <br />
  <sub>Lade Dateien hoch und stelle Fragen in natürlicher Sprache, um Antworten in deinen Dokumenten und Bildern zu finden.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Antworten mehrerer Modelle direkt vergleichen</strong>
  <br />
  <img width="700" alt="ORBIT fragt mehrere Modelle und Datenquellen gleichzeitig ab, verknüpft die Ergebnisse und erstellt Inhalte" src="https://github.com/user-attachments/assets/54c79988-e8ae-4990-824e-208d365d6bab" />
  <br />
  <sub>Befrage mehrere Modelle und Datenquellen gleichzeitig. Verknüpfe die Ergebnisse, leite Erkenntnisse ab und erstelle daraus Inhalte. Die Demo zeigt, wie <a href="docs/tutorial/customer-360-cross-adapter.md">Customer 360 mehrere Adapter kombiniert</a> und dabei verschiedene Modelle und Skills nutzt.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Agenten mit MCP-Tools verbinden</strong>
  <br />
  <img width="700" alt="Aufruf eines MCP-Tools" src="https://github.com/user-attachments/assets/2e3ea9a0-d0fa-4592-a8fd-7a210fccfdc5" />
  <br />
  <sub>Konfiguriere MCP-Server zentral und rufe ihre Tools über deinen ORBIT-Client auf.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>KI-gestützte Entscheidungen in Echtzeit</strong>
  <br />
  <img width="700" alt="ORBIT wählt in der Fahrsimulation Decision Car Simulation die Fahrspur aus" src="https://github.com/user-attachments/assets/cc4d9839-263b-4632-b0a2-770b90121e57" />
  <br />
  <sub>Lass dir anhand des Kontexts schnell strukturierte Entscheidungen mit Wahrscheinlichkeiten liefern, um Anfragen weiterzuleiten, Tickets zu priorisieren und Inhalte zu moderieren.</sub>
  <br />
</p>

</details>

## Schnellstart

<!-- **[Try the ORBIT Sandbox →](https://orbit.schmitech.ca/)** The quickest way to see what ORBIT can do: explore interactive demos in your browser, with no installation or account required. -->

Sobald Docker läuft, kannst du ORBIT mit dem mitgelieferten lokalen Modell starten. Du brauchst keinen API-Schlüssel.

```bash
docker pull schmitech/orbit-ollama:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-ollama:latest
```

Beim ersten Start werden die Modelle heruntergeladen. Das kann einige Minuten dauern. Mit `docker logs -f orbit` verfolgst du den Fortschritt.

Öffne [OrbitChat](http://localhost:5173), um zu chatten oder ein Dokument hochzuladen. Du kannst ORBIT auch über das OpenAI SDK (`pip install openai`) aufrufen.

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # Die Sitzung ist an den ursprünglichen API-Schlüssel gebunden. Nutze bei einem Schlüsselwechsel eine neue ID.
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",
    messages=[{"role": "user", "content": "Begrüße mich in einem Satz."}],
)
print(response.choices[0].message.content)
```

Als Nächstes kannst du [deine eigenen Daten anbinden](docs/tutorial/connecting-your-own-data.md).

### Weitere Startmöglichkeiten

<details>
<summary><strong>llama.cpp, OpenAI, Gemini, OpenRouter oder Cohere mit Docker nutzen</strong></summary>

Jedes vorgefertigte Image enthält den ORBIT-Server, die Weboberfläche OrbitChat und eine Chatfunktion für PDF-, Word-, Excel- und Markdown-Dateien sowie Bilder. Wähle **eine** Variante aus.

| Variante | Image | Voraussetzungen |
| :--- | :--- | :--- |
| **Ollama** | `schmitech/orbit-ollama:latest` | Lokale Inferenz mit integriertem Ollama, kein API-Schlüssel erforderlich. |
| **llama.cpp (CPU)** | `schmitech/orbit-llamacpp:latest` | Lokale Inferenz mit integriertem llama.cpp, kein API-Schlüssel erforderlich. |
| **llama.cpp (NVIDIA GPU)** | `orbit-llamacpp-cuda`, noch nicht veröffentlicht | [Image selbst bauen](docker/FLAVOR_IMAGES_PLAYBOOK.md#the-cuda-image). Du benötigst eine NVIDIA-GPU und das NVIDIA Container Toolkit. |
| **OpenAI** | `schmitech/orbit-openai:latest` | Exportiere `OPENAI_API_KEY` in deiner Shell. |
| **Gemini** | `schmitech/orbit-gemini:latest` | Exportiere `GOOGLE_API_KEY` in deiner Shell. |
| **OpenRouter** | `schmitech/orbit-openrouter:latest` | Exportiere `OPENROUTER_API_KEY` in deiner Shell. Kostenlose Modelle verfügbar. |
| **Cohere** | `schmitech/orbit-cohere:latest` | Exportiere `COHERE_API_KEY` in deiner Shell. |

Wir veröffentlichen nur das Tag `:latest`, damit du bei jedem Abruf die neuesten Sicherheitskorrekturen erhältst.

Die Cloud-Varianten lesen den API-Schlüssel aus deiner Shell. Ersetze den Platzhalter in der Zeile mit `export` durch deinen Schlüssel. Hinter `-e` muss der **Name** der Variablen stehen. Bei `-e sk-...` beendet sich der Container mit der Meldung `requires OPENAI_API_KEY to be set`. Führe in diesem Fall vor dem nächsten Versuch `docker rm -f orbit` aus.

**llama.cpp (CPU)**

```bash
docker pull schmitech/orbit-llamacpp:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-llamacpp:latest
```

Beim ersten Start werden rund 4,2 GB an Modellen heruntergeladen. Gemma 4 E2B verarbeitet Chats und Bilder, `nomic-embed-text` übernimmt die Dokumentensuche. Für ein anderes GGUF-Modell ergänze `-e LLAMACPP_MODEL_URL=<URL der .gguf-Datei>` und für die zugehörige Vision-Datei `-e LLAMACPP_MMPROJ_URL=<URL>`. Gibt es keine solche Datei, verwende `-e LLAMACPP_MMPROJ_URL=`.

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

Falls du bereits eine andere Variante gestartet hast, entferne zuerst den Container mit `docker rm -f orbit`. Deine Daten bleiben im Volume `orbit-data` erhalten.

Öffne nach dem Start [OrbitChat](http://localhost:5173), um zu chatten oder ein Dokument hochzuladen. Die API erreichst du unter [http://localhost:3000](http://localhost:3000). Für den Dokumentenchat-Adapter ist der API-Schlüssel `multimodal` vorkonfiguriert.

Die Zugangsdaten für die [Verwaltungskonsole](http://localhost:3000/admin) findest du mit `docker logs orbit | grep -A3 "one-time admin password"` im Containerprotokoll.

Verfolge den Start mit `docker logs -f orbit`. Daten bleiben in `orbit-data` gespeichert. Die Varianten mit Ollama und llama.cpp speichern heruntergeladene Modelle zusätzlich in `orbit-models`.

Weitere Informationen findest du im [Docker-Leitfaden](docker/README.md#flavor-images-recommended-pull-and-run).

</details>

<details>
<summary><strong>Bei der Verwaltungskonsole der Docker-Installation anmelden</strong></summary>

Für die Anmeldung bei der [Verwaltungskonsole](http://localhost:3000/admin) benötigst du das einmalig beim Deployment erzeugte Administratorpasswort. Es ist nicht im Image enthalten. Lies es aus dem Containerprotokoll aus.

```bash
docker logs orbit | grep -A3 "one-time admin password"
```

Suche nach einer Ausgabe wie dieser.

```text
Generated a one-time admin password for this deployment (not stored anywhere else):
  username: admin
  password: <generated password>
```

Bewahre das Passwort auf. Beim Entfernen des Containers wird sein Protokoll gelöscht. Das Administratorkonto bleibt im Volume `orbit-data` erhalten.

</details>

<details>
<summary><strong>Lokal ohne Docker ausführen</strong></summary>

**Voraussetzungen**. Du benötigst Python ab Version 3.12, eine Internetverbindung für Downloads und eine laufende [Ollama](https://ollama.com/)-Installation. Starte bei Bedarf `ollama serve` in einem separaten Terminal. Unter Windows folgst du der [Installationsanleitung](install/windows.md).

```bash
curl -LO https://github.com/schmitech/orbit/releases/download/v2.5.6/orbit-2.5.6.tar.gz
tar -xzf orbit-2.5.6.tar.gz && cd orbit-2.5.6
./install/setup.sh --profile default

ollama pull gemma4:e2b
# Für Datei- und multimodale Adapter erforderlich
ollama pull nomic-embed-text

./bin/orbit.sh start
./bin/orbit.sh status
```

Öffne die [Verwaltungskonsole](http://localhost:3000/admin) und melde dich mit dem Benutzernamen `admin` und dem Passwort `ChangeMe!2026` an.

### Deine erste Nachricht senden

Für einen schnellen Funktionstest ist im Release der Schlüssel `default-key` für den Adapter `simple-chat` vorkonfiguriert.

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: default-key' \
  -H 'X-Session-ID: readme-smoke-test' \
  -d '{
    "messages": [
      {"role": "user", "content": "Begrüße mich in einem Satz."}
    ],
    "stream": false
  }'
```

Alternativ kannst du das OpenAI SDK (`pip install openai`) verwenden.

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # Die Sitzung ist an den ursprünglichen API-Schlüssel gebunden. Nutze bei einem Schlüsselwechsel eine neue ID.
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",  # Name des ORBIT-Adapters. Jeder Adapter kann das Standardmodell überschreiben.
    messages=[{"role": "user", "content": "Begrüße mich in einem Satz."}],
)
print(response.choices[0].message.content)
```

Im Tutorial [Dein erster Chat](docs/tutorial/first-chat.md) erfährst du, wie du einen API-Schlüssel erstellst. Für Container gibt es den [Docker-Schnellstart](docker/README.md#flavor-images-recommended-pull-and-run).

</details>

<details>
<summary><strong>Modelle und Datenquellen konfigurieren</strong></summary>

Standardmäßig nutzt ORBIT Ollama mit dem Profil `gemma4-e2b-cpu` für das Modell `gemma4:e2b`.

- **Servereinstellungen** findest du in [`config/config.yaml`](config/config.yaml).
- **Anbieter** aktivierst du in [`config/inference.yaml`](config/inference.yaml). Hinterlege die Zugangsdaten in `.env` und wähle den Anbieter global oder pro Adapter aus.
- **Ollama-Profile** konfigurierst du in [`config/ollama.yaml`](config/ollama.yaml).
- **Daten und Tools** bindest du über Adapter in [`config/adapters.yaml`](config/adapters.yaml) und [`config/adapters/`](config/adapters/) an. Starte mit dem [Adapterleitfaden](docs/adapters/adapters.md) oder den [Intent-Vorlagen](examples/intent-templates/).

Unter [Vorbereitung](docs/tutorial/before-you-start.md) erfährst du, wie du die Installation prüfst, die Dateisuche einrichtest und API-Schlüssel verwaltest.

</details>

<details>
<summary><strong>Im Terminal oder Browser chatten</strong></summary>

Verwende [orbit-cli](clients/orbit-cli/) im Terminal mit Node.js ab Version 20.

```bash
npm install -g @schmitech/orbit-cli@latest
orbit-chat --url http://localhost:3000 --key default-key
```

Du kannst auch [OrbitChat](clients/orbitchat/) im Browser starten.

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

OrbitChat öffnet sich unter [http://localhost:5173](http://localhost:5173). Weitere Optionen findest du in der [Beispielkonfiguration](clients/orbitchat/orbitchat.yaml.example).

</details>

## Warum ORBIT

ORBIT vereint KI-Gateway, Suchmaschine und Laufzeitumgebung für Agenten in einem Projekt unter der Apache-Lizenz 2.0. Alle Funktionen sind frei verfügbar.

| Funktion | Möglichkeiten |
| :--- | :--- |
| **Datenanbindung** | Frage Dateien, SQL- und NoSQL-Datenbanken, Vektorspeicher und APIs über YAML-konfigurierte Adapter ab. Nutze hybride Suche und Reranking. SQL- und HTTP-Adapter unterstützen auch Rückfragen. |
| **Modellwahl** | Nutze lokale und gehostete Modelle über eine OpenAI-kompatible API mit Ausweichanbietern. Die [automatische Modellwahl](docs/adapters/auto-model-selection.md) kann einfache Anfragen an schnellere oder günstigere Modelle und komplexe Aufgaben an leistungsfähigere Modelle weiterleiten. |
| **Agenten für konkrete Aufgaben** | Binde [MCP-Tools](docs/tutorial/mcp-tool-calling.md) ein, auch von [Servern mit OAuth-Anmeldung](docs/adapters/mcp-agent.md). Leite Anfragen an spezialisierte Skills weiter und koordiniere Agenten über A2A oder asynchrone Nachrichten. |
| **Multimodale Anwendungen** | Verarbeite Dokumente und Bilder, entwickle Sprachanwendungen und erzeuge Bilder, Audio und Videos. |
| **Eigene Chat-Anwendungen** | Entwickle mit dem [TypeScript/JavaScript-Client](clients/node-api/) eigene Apps mit Streaming, Datei-Uploads, Gesprächsverlauf, Autovervollständigung und Feedback. |
| **Echtzeitentscheidungen** | Erhalte strukturierte Auswahlmöglichkeiten, Ja-Nein-Antworten und Bewertungen mit Wahrscheinlichkeiten für die Weiterleitung von Anfragen, die Priorisierung von Tickets und die Moderation. |
| **Eigene Infrastruktur** | Betreibe ORBIT vor Ort oder in einer privaten Cloud. Mit lokalen Modellen ist auch der Betrieb in physisch isolierten Netzen möglich. |
| **Kostenkontrolle** | Lege Tages-, Wochen- oder Monatsbudgets für das gesamte System oder pro Modell, Benutzer oder API-Schlüssel fest. Bei Überschreitung eines Schwellenwerts erhältst du eine [Warnung per signiertem Webhook](docs/token-usage-and-cost-tracking.md#cost-alerts). |
| **Sicherheit und Betrieb** | Nutze Single Sign-on (SSO), rollenbasierte Zugriffskontrolle, Erkennung personenbezogener Daten, Moderation, Kontingente, Auditprotokolle und Kostenschätzungen. Eine Verwaltungskonsole erleichtert den täglichen Betrieb. |

ORBIT speichert interne Daten wie Benutzer, API-Schlüssel, Prompts, Chatverläufe und Auditprotokolle in **SQLite** (Standard), **PostgreSQL** oder **MongoDB**. Wähle das Backend in [`config/config.yaml`](config/config.yaml) über `internal_services.backend.type` aus. Die Datenbankschemata findest du unter [SQLite](docs/sqlite-schema.md) und [PostgreSQL](docs/postgres-schema.md).

Unter [Für wen eignet sich ORBIT?](docs/ORBIT_AUDIENCE_MATRIX.md) findest du je nach Organisation und Bedarf passende Funktionen und Ideen für Pilotprojekte.

## Neuigkeiten

**Dezember 2026**

- [Budgets und Kostenwarnungen](docs/token-usage-and-cost-tracking.md#cost-alerts). Lege Tages-, Wochen- oder Monatsbudgets für das gesamte System oder je Anbieter, Modell, Adapter, Benutzer oder API-Schlüssel fest. Ein signierter Webhook informiert dich, wenn die Ausgaben den Schwellenwert überschreiten.
- [Kosten pro Benutzer](docs/token-usage-and-cost-tracking.md). Filtere in der Verwaltungskonsole auf der Registerkarte Costs nach einem Benutzer, um Modelle, Tageskosten und Gesamtsumme anzuzeigen.
- Aktiviere die [Auswahl des Denkaufwands pro Anfrage](docs/adapters/adapter-configuration.md#client-selectable-thinking-effort), damit Clients zwischen den von der Administration zugelassenen Stufen wählen können.
- Sicherheitskorrekturen für Rollen, Sitzungen, Zwei-Faktor-Authentifizierung, API-Schlüssel und Adapter.
- MCP-Server und MCP-Client von ORBIT unterstützen MCP 2026-07-28 und bleiben mit älteren Versionen kompatibel.

**November 2026**

- Neue [Verfahren zur Dokumentaufteilung](docs/roadmap/chunking/chunking-strategies.md). Die hierarchische Variante ergänzt jeden Treffer um den umgebenden Text. Für lange Fließtexte eignet sich die Aufteilung nach Satzgrenzen.
- [Laya-Entscheidungsmodelle](docs/adapters/decision-models.md) laufen direkt in ORBIT und benötigen keinen externen Dienst.

Alle Versionen findest du im [Änderungsprotokoll](CHANGELOG.md).

## Einsatzbereiche

ORBIT eignet sich besonders für folgende Aufgaben.

- SQL- und NoSQL-Datenbanken, Dokumente und APIs über einen gemeinsamen Endpunkt in natürlicher Sprache abfragen
- ORBIT auf eigener Infrastruktur betreiben, auch mit lokalen Modellen in physisch isolierten Netzen
- SSO, rollenbasierte Zugriffskontrolle und Auditprotokolle ohne kostenpflichtiges Abonnement nutzen

Die [Funktionsübersicht](docs/ORBIT_CAPABILITY_MATRIX.md) enthält alle Funktionen. Du nutzt bereits Open WebUI? [Verbinde es mit ORBIT](docs/openwebui/openwebui-integration.md).

## Weitere Ressourcen

| Ziel | Ressourcen auf Englisch |
| :--- | :--- |
| **ORBIT kennenlernen** | [Tutorial](docs/tutorial.md) · [Erster Chat](docs/tutorial/first-chat.md) · [HTTP-APIs](docs/tutorial/http-apis.md) |
| **Private Daten anbinden** | [Dateien](docs/adapters/file-adapter-guide.md) · [Vektorspeicher](docs/vector-stores/vector_store_integration_guide.md) · [SQL](docs/sql-retriever-architecture.md) · [Intent-Vorlagen](examples/intent-templates/) · [Adaptersystem im Überblick](docs/adapters/adapters.md) |
| **Agenten entwickeln** | [MCP-Tools](docs/tutorial/mcp-tool-calling.md) · [Automatische Skill-Auswahl](docs/tutorial/auto-skill-routing.md) · [A2A](docs/a2a-protocol.md) · [Adapter erstellen](docs/adapters/adapter-creation.md) |
| **Entscheidungen in Echtzeit treffen** | [Entscheidungsmodelle](docs/adapters/decision-models.md) · [Automatische Modellwahl](docs/adapters/auto-model-selection.md) · [Triage-Rush-Demo](examples/triage-rush-game/) · [Sentiment Pulse](examples/sentiment-pulse/) |
| **Produktivbetrieb einrichten** | [Authentifizierung](docs/authentication.md) · [Kostenverfolgung](docs/token-usage-and-cost-tracking.md) · [Ratenbegrenzung](docs/rate-limiting-architecture.md) · [Fehlertoleranz](docs/fault-tolerance/fault-tolerance-architecture.md) |
| **Client verwenden** | [OrbitChat](clients/orbitchat/) · [Sprachkommunikation in Echtzeit](clients/realtime-voice/) · [Node.js SDK](clients/node-api/) · [Python-API-Beispiel](examples/openai-compatible-api/chat_completions.py) |

Wenn du mehr über die Funktionsweise von ORBIT erfahren möchtest, frage [DeepWiki](https://deepwiki.com/schmitech/orbit) „Wie gelangt eine Chat-Anfrage von der API zum Suchadapter?“ Anschließend kannst du Detailfragen zum Code stellen. Installationsanleitungen und Informationen zur Architektur findest du im [Dokumentationsverzeichnis](docs/README.md).

## Mitwirken

Wir freuen uns über neue Suchmodule und Anbieterintegrationen, Bereitstellungsanleitungen, Tests, Fehlerbehebungen und Dokumentation. Lies zuerst [CONTRIBUTING.md](CONTRIBUTING.md). Danach kannst du [ein Issue eröffnen](https://github.com/schmitech/orbit/issues) oder [eine Diskussion starten](https://github.com/schmitech/orbit/discussions).

[Remsy Schmilinsky](https://www.linkedin.com/in/remsy/) betreut das Projekt.

## Lizenz

ORBIT steht unter der [Apache-Lizenz 2.0](LICENSE).
