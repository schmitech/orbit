<div align="center">
  <a href="https://orbit.schmitech.ca/?utm_source=github&utm_medium=readme&utm_campaign=try_orbit&utm_content=logo">
    <img src="https://github.com/user-attachments/assets/565d48af-1dc5-49cb-a1d4-77f4e696662c" alt="ORBIT" width="160" />
  </a>

  # ORBIT

  <p><a href="README.md" lang="en">English</a> · <a href="README.zh-CN.md" lang="zh-CN">简体中文</a> · <strong>Español</strong> · <a href="README.fr.md" lang="fr">Français</a> · <a href="README.ja.md" lang="ja">日本語</a> · <a href="README.de.md" lang="de">Deutsch</a> · <a href="README.pt-BR.md" lang="pt-BR">Português (Brasil)</a> · <a href="README.ko.md" lang="ko">한국어</a></p>

  **Open Retrieval-Based Inference Toolkit**

  **Consulta tus bases de datos, documentos y API desde un único punto de acceso compatible con OpenAI.**
  ORBIT es una pasarela de IA autoalojada para la generación aumentada por recuperación (RAG), los agentes y las consultas en lenguaje natural. Funciona con modelos locales o en la nube.

  <p>
    <a href="#inicio-rápido">Inicio rápido</a>
    &nbsp;·&nbsp;
    <a href="#casos-de-uso">Casos de uso</a>
    &nbsp;·&nbsp;
    <a href="#más-demostraciones">Más demostraciones</a>
    &nbsp;·&nbsp;
    <a href="docs/">Documentación en inglés</a>
  </p>
</div>

<p align="center">
  <a href="https://github.com/schmitech/orbit/stargazers"><img src="https://img.shields.io/github/stars/schmitech/orbit?style=social" alt="Estrellas en GitHub" /></a>
  <a href="https://github.com/schmitech/orbit/releases/latest"><img src="https://img.shields.io/github/v/release/schmitech/orbit?label=release" alt="Última versión" /></a>
  <a href="https://opensource.org/licenses/Apache-2.0"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Licencia Apache 2.0" /></a>
  <a href="https://deepwiki.com/schmitech/orbit"><img src="https://img.shields.io/badge/Ask-DeepWiki-0077B5" alt="Pregunta a DeepWiki sobre el código de ORBIT" /></a>
</p>

<br/>

<p align="center">
  <strong>Panel de administración de ORBIT</strong>
  <br />
  <img width="700" alt="Panel de ORBIT con supervisión de recursos, claves de API, usuarios, registros de auditoría y herramientas MCP" src="https://github.com/user-attachments/assets/9d56a174-fbf1-4caa-887b-691c4f1b07a7" />
  <br />
  <sub>Todo listo para producción desde el primer día. Supervisa recursos y gestiona claves de API, usuarios, registros de auditoría y herramientas MCP desde un mismo panel, sin funciones de pago.</sub>
  <br />
</p>

<p align="center">
  ⭐ ¿Te gusta ORBIT? <strong><a href="https://github.com/schmitech/orbit">Dale una estrella en GitHub</a></strong>.<br />
  Tu estrella ayuda a otros desarrolladores a descubrir ORBIT y muestra a quienes mantienen el proyecto que valoras su trabajo.
</p>

## Más demostraciones

<details>
<summary><strong>Explora las demostraciones de consultas a datos y documentos, uso de varios modelos, MCP y toma de decisiones</strong></summary>

<br/>

<p align="center">
  <strong>Conversa con tus datos</strong>
  <br />
  <img width="700" alt="ORBIT responde a preguntas y analiza datos de las fuentes conectadas" src="https://github.com/user-attachments/assets/1f6f7cdd-992f-4ba0-93f0-030cfc9fff65" />
  <br />
  <sub>Haz preguntas en lenguaje natural para explorar tus datos, detectar tendencias y sacar conclusiones.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Consulta tus documentos e imágenes</strong>
  <br />
  <img width="700" alt="El agente multimodal de ORBIT responde a preguntas sobre documentos e imágenes que has subido" src="https://github.com/user-attachments/assets/8526017b-756c-420d-b880-8ebe1a5dd33e" />
  <br />
  <sub>Sube archivos y haz preguntas en lenguaje natural para encontrar respuestas en tus documentos e imágenes.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Contrasta las respuestas de varios modelos a la vez</strong>
  <br />
  <img width="700" alt="ORBIT consulta varios modelos y fuentes de datos a la vez, relaciona los resultados y genera contenido" src="https://github.com/user-attachments/assets/54c79988-e8ae-4990-824e-208d365d6bab" />
  <br />
  <sub>Consulta varios modelos y fuentes de datos en paralelo. Combina los resultados para sacar conclusiones y generar contenido. Esta demostración de <a href="docs/tutorial/customer-360-cross-adapter.md">Customer 360</a> combina varios adaptadores, modelos y habilidades.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Conecta tus agentes a herramientas MCP</strong>
  <br />
  <img width="700" alt="Llamada a herramientas MCP" src="https://github.com/user-attachments/assets/2e3ea9a0-d0fa-4592-a8fd-7a210fccfdc5" />
  <br />
  <sub>Configura los servidores MCP en un solo lugar y llama a sus herramientas desde tu cliente de ORBIT.</sub>
  <br />
</p>

<br/>

<p align="center">
  <strong>Decisiones en tiempo real con IA</strong>
  <br />
  <img width="700" alt="ORBIT elige el carril en el juego de conducción Decision Car Simulation" src="https://github.com/user-attachments/assets/cc4d9839-263b-4632-b0a2-770b90121e57" />
  <br />
  <sub>A partir del contexto, obtén decisiones estructuradas con probabilidades para dirigir solicitudes, clasificar incidencias y moderar contenido en tiempo real.</sub>
  <br />
</p>

</details>

## Inicio rápido

<!-- **[Try the ORBIT Sandbox →](https://orbit.schmitech.ca/)** The quickest way to see what ORBIT can do: explore interactive demos in your browser, with no installation or account required. -->

Con Docker en marcha, inicia ORBIT con el modelo local incluido. No necesitas una clave de API.

```bash
docker pull schmitech/orbit-ollama:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-ollama:latest
```

La descarga de los modelos durante el primer inicio puede tardar unos minutos. Sigue el progreso con `docker logs -f orbit`.

Abre [OrbitChat](http://localhost:5173) para conversar o subir un documento. También puedes llamar a ORBIT con el SDK oficial de OpenAI (`pip install openai`).

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # La sesión pertenece a la clave de API que la creó. Si cambias de clave, usa otro ID.
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",
    messages=[{"role": "user", "content": "Saluda en una frase."}],
)
print(response.choices[0].message.content)
```

A continuación, [conecta tus propios datos](docs/tutorial/connecting-your-own-data.md).

### Otras formas de ejecutar ORBIT

<details>
<summary><strong>Usa llama.cpp, OpenAI, Gemini, OpenRouter o Cohere con Docker</strong></summary>

Cada imagen precompilada incluye el servidor ORBIT, la interfaz web OrbitChat y la opción de consultar archivos PDF, Word, Excel, imágenes y Markdown. Elige **una** variante.

| Variante | Imagen | Requisitos |
| :--- | :--- | :--- |
| **Ollama** | `schmitech/orbit-ollama:latest` | Inferencia local con Ollama incluido, sin clave de API. |
| **llama.cpp (CPU)** | `schmitech/orbit-llamacpp:latest` | Inferencia local con llama.cpp incluido, sin clave de API. |
| **llama.cpp (NVIDIA GPU)** | `orbit-llamacpp-cuda`, aún sin publicar | [Compila la imagen](docker/FLAVOR_IMAGES_PLAYBOOK.md#the-cuda-image). Necesitas una GPU NVIDIA y NVIDIA Container Toolkit. |
| **OpenAI** | `schmitech/orbit-openai:latest` | Exporta `OPENAI_API_KEY` en tu terminal. |
| **Gemini** | `schmitech/orbit-gemini:latest` | Exporta `GOOGLE_API_KEY` en tu terminal. |
| **OpenRouter** | `schmitech/orbit-openrouter:latest` | Exporta `OPENROUTER_API_KEY` en tu terminal. Hay modelos gratuitos. |
| **Cohere** | `schmitech/orbit-cohere:latest` | Exporta `COHERE_API_KEY` en tu terminal. |

Solo se publica la etiqueta `:latest` para que cada descarga incluya las últimas correcciones de seguridad.

Las variantes en la nube leen la clave de API del entorno de tu terminal. Sustituye el valor de ejemplo en la línea `export` por tu clave y conserva el **nombre** de la variable después de `-e`. Si usas `-e sk-...`, el contenedor se detendrá con el mensaje `requires OPENAI_API_KEY to be set`. En ese caso, ejecuta `docker rm -f orbit` antes de volver a intentarlo.

**llama.cpp (CPU)**

```bash
docker pull schmitech/orbit-llamacpp:latest
docker run -d --name orbit \
  -p 127.0.0.1:5173:5173 -p 127.0.0.1:3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-llamacpp:latest
```

Al iniciarse por primera vez, ORBIT descarga unos 4,2 GB de modelos. Usa Gemma 4 E2B para el chat y las imágenes, y `nomic-embed-text` para buscar en documentos. Para usar otro modelo GGUF, añade `-e LLAMACPP_MODEL_URL=<URL del archivo .gguf>` y `-e LLAMACPP_MMPROJ_URL=<URL>` para su archivo de visión. Si no lo tiene, usa `-e LLAMACPP_MMPROJ_URL=`.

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

Si ya iniciaste otra variante, elimina primero el contenedor con `docker rm -f orbit`. Los datos se conservan en el volumen `orbit-data`.

Cuando termine el arranque, abre [OrbitChat](http://localhost:5173) para conversar o subir un documento. La API está disponible en [http://localhost:3000](http://localhost:3000). Para el adaptador de consultas a documentos, usa la clave de API incluida `multimodal`.

Para acceder al [panel de administración](http://localhost:3000/admin), busca el nombre de usuario y la contraseña generados en el registro del contenedor con `docker logs orbit | grep -A3 "one-time admin password"`.

Sigue el arranque con `docker logs -f orbit`. Los datos se guardan en `orbit-data`. Las variantes de Ollama y llama.cpp también guardan los modelos descargados en `orbit-models`.

Consulta la [guía de Docker](docker/README.md#flavor-images-recommended-pull-and-run) para conocer los detalles.

</details>

<details>
<summary><strong>Acceder al panel de administración con Docker</strong></summary>

Para entrar en el [panel de administración](http://localhost:3000/admin), recupera del registro del contenedor la contraseña de administrador que se genera una sola vez por despliegue. La imagen no incluye esa contraseña.

```bash
docker logs orbit | grep -A3 "one-time admin password"
```

Busca un mensaje como este.

```text
Generated a one-time admin password for this deployment (not stored anywhere else):
  username: admin
  password: <generated password>
```

Guarda la contraseña. Al eliminar el contenedor se borra su registro, pero la cuenta de administrador permanece en el volumen `orbit-data`.

</details>

<details>
<summary><strong>Ejecutar ORBIT en local sin Docker</strong></summary>

**Requisitos previos**. Necesitas Python 3.12 o posterior, conexión a Internet para las descargas y [Ollama](https://ollama.com/) instalado y en ejecución. Si hace falta, ejecuta `ollama serve` en otra terminal. En Windows, sigue la [guía de instalación](install/windows.md).

```bash
curl -LO https://github.com/schmitech/orbit/releases/download/v2.5.6/orbit-2.5.6.tar.gz
tar -xzf orbit-2.5.6.tar.gz && cd orbit-2.5.6
./install/setup.sh --profile default

ollama pull gemma4:e2b
# Necesario para los adaptadores de archivos y los multimodales
ollama pull nomic-embed-text

./bin/orbit.sh start
./bin/orbit.sh status
```

Abre el [panel de administración](http://localhost:3000/admin) e inicia sesión con el usuario `admin` y la contraseña `ChangeMe!2026`.

### Envía tu primer mensaje

Para hacer una prueba rápida, usa la clave `default-key` que viene asociada al adaptador `simple-chat`.

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: default-key' \
  -H 'X-Session-ID: readme-smoke-test' \
  -d '{
    "messages": [
      {"role": "user", "content": "Saluda en una frase."}
    ],
    "stream": false
  }'
```

También puedes usar el SDK de OpenAI (`pip install openai`).

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:3000/v1",
    api_key="default-key",
    # La sesión pertenece a la clave de API que la creó. Si cambias de clave, usa otro ID.
    default_headers={"X-Session-ID": "simple-chat-demo"},
)

response = client.chat.completions.create(
    model="simple-chat",  # nombre del adaptador de ORBIT. Cada adaptador puede cambiar el modelo de IA predeterminado.
    messages=[{"role": "user", "content": "Saluda en una frase."}],
)
print(response.choices[0].message.content)
```

Sigue el tutorial [Tu primera conversación](docs/tutorial/first-chat.md) para crear una clave de API. Si usas contenedores, consulta el [inicio rápido con Docker](docker/README.md#flavor-images-recommended-pull-and-run).

</details>

<details>
<summary><strong>Configurar modelos y fuentes de datos</strong></summary>

La configuración predeterminada usa Ollama con el perfil `gemma4-e2b-cpu`, que corresponde al modelo `gemma4:e2b`.

- **Configuración del servidor** en [`config/config.yaml`](config/config.yaml).
- **Proveedores**. Activa un proveedor en [`config/inference.yaml`](config/inference.yaml), configura sus credenciales en `.env` y selecciónalo para todo el sistema o para cada adaptador.
- **Perfiles de Ollama** en [`config/ollama.yaml`](config/ollama.yaml).
- **Datos y herramientas**. Configura los adaptadores en [`config/adapters.yaml`](config/adapters.yaml) y [`config/adapters/`](config/adapters/). Empieza por la [guía de adaptadores](docs/adapters/adapters.md) o las [plantillas de intención](examples/intent-templates/).

Consulta [Antes de empezar](docs/tutorial/before-you-start.md) para verificar la instalación, configurar la búsqueda en archivos y gestionar las claves de API.

</details>

<details>
<summary><strong>Conversar desde la terminal o el navegador</strong></summary>

Usa [orbit-cli](clients/orbit-cli/) desde la terminal con Node.js 20 o posterior.

```bash
npm install -g @schmitech/orbit-cli@latest
orbit-chat --url http://localhost:3000 --key default-key
```

También puedes abrir [OrbitChat](clients/orbitchat/) en el navegador.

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

OrbitChat se abre en [http://localhost:5173](http://localhost:5173). Encontrarás más opciones en la [configuración de ejemplo](clients/orbitchat/orbitchat.yaml.example).

</details>

## Ventajas de ORBIT

ORBIT reúne una pasarela de IA, un motor de recuperación de información y un entorno para ejecutar agentes en un solo proyecto con licencia Apache 2.0. Todas las funciones están disponibles sin coste adicional.

| Función | Qué puedes hacer |
| :--- | :--- |
| **Conexión a tus datos** | Consulta archivos, bases de datos SQL y NoSQL, almacenes vectoriales y API mediante adaptadores configurados en YAML. Usa búsqueda híbrida y reordenación de resultados. Los adaptadores SQL y HTTP también admiten preguntas de seguimiento. |
| **Elección de modelos** | Usa modelos locales o en la nube mediante una API compatible con OpenAI, con proveedores de respaldo. La [selección automática de modelos](docs/adapters/auto-model-selection.md) dirige las solicitudes sencillas a un modelo más rápido o económico y las complejas a uno más potente. |
| **Agentes que ejecutan tareas** | Conecta [herramientas MCP](docs/tutorial/mcp-tool-calling.md), incluso de [servidores que requieren autenticación OAuth](docs/adapters/mcp-agent.md). Dirige las solicitudes a habilidades especializadas y coordina agentes mediante A2A o mensajería asíncrona. |
| **Interacción multimodal** | Procesa documentos e imágenes, crea aplicaciones de voz y genera imágenes, audio y vídeo. |
| **Chat personalizado** | Crea aplicaciones de chat con el [cliente de TypeScript/JavaScript](clients/node-api/). Admite respuestas en streaming, carga de archivos, historial de conversaciones, autocompletado y comentarios de los usuarios. |
| **Decisiones en tiempo real** | Obtén opciones estructuradas, respuestas de sí o no y puntuaciones con probabilidades para dirigir solicitudes, clasificar incidencias y moderar contenido. |
| **Infraestructura propia** | Aloja ORBIT en tus instalaciones o en una nube privada. Con modelos locales, también puedes usarlo en redes físicamente aisladas. |
| **Control del gasto** | Fija presupuestos diarios, semanales o mensuales para todo el sistema o por modelo, usuario o clave de API. Recibe una [alerta mediante un webhook firmado](docs/token-usage-and-cost-tracking.md#cost-alerts) cuando el gasto supere un umbral. |
| **Seguridad y operaciones** | Gestiona el acceso con inicio de sesión único (SSO) y permisos por rol. El panel de administración incluye detección de datos personales, moderación, cuotas, registros de auditoría y estimaciones de costes. |

ORBIT guarda sus datos internos (usuarios, claves de API, instrucciones, historial de conversaciones y registros de auditoría) en **SQLite** (opción predeterminada), **PostgreSQL** o **MongoDB**. Elige el motor con `internal_services.backend.type` en [`config/config.yaml`](config/config.yaml). Consulta los esquemas de [SQLite](docs/sqlite-schema.md) y [PostgreSQL](docs/postgres-schema.md).

Descubre [a quién va dirigido ORBIT](docs/ORBIT_AUDIENCE_MATRIX.md) según el tipo de organización, sus necesidades, las funciones pertinentes y posibles proyectos piloto.

## Novedades

**Diciembre de 2026**

- [Presupuestos y alertas de gasto](docs/token-usage-and-cost-tracking.md#cost-alerts). Fija presupuestos diarios, semanales o mensuales para todo el sistema o por proveedor, modelo, adaptador, usuario o clave de API. Recibe un webhook firmado al superar el umbral de gasto.
- [Gasto por usuario](docs/token-usage-and-cost-tracking.md). Filtra la pestaña Costs del panel de administración por usuario para ver los modelos utilizados, el gasto diario y el total.
- Activa la opción de [ajustar el esfuerzo de razonamiento por solicitud](docs/adapters/adapter-configuration.md#client-selectable-thinking-effort) para que los clientes elijan entre los niveles permitidos por el administrador.
- Correcciones de seguridad en roles, sesiones, autenticación de dos factores, claves de API y adaptadores.
- El servidor y el cliente MCP de ORBIT admiten MCP 2026-07-28 y siguen siendo compatibles con versiones anteriores.

**Noviembre de 2026**

- Nuevas [estrategias de segmentación de documentos](docs/roadmap/chunking/chunking-strategies.md). La jerárquica añade contexto a cada coincidencia. La que prioriza las oraciones resulta útil para textos largos.
- Los [modelos de decisión Laya](docs/adapters/decision-models.md) se ejecutan en ORBIT sin servicios externos.

Consulta el [registro de cambios](CHANGELOG.md) de todas las versiones.

## Casos de uso

ORBIT puede ser útil si quieres hacer lo siguiente.

- Consultar bases de datos SQL y NoSQL, documentos y API en lenguaje natural desde un único punto de acceso.
- Usar tu propia infraestructura, incluso en redes aisladas con modelos locales.
- Disponer de SSO, control de acceso por roles y registros de auditoría sin pagar una suscripción.

Consulta la [lista completa de funciones](docs/ORBIT_CAPABILITY_MATRIX.md). ¿Ya usas Open WebUI? [Conéctalo a ORBIT](docs/openwebui/openwebui-integration.md).

## Más recursos

| Quiero… | Recursos en inglés |
| :--- | :--- |
| **Aprender a usar ORBIT** | [Tutorial](docs/tutorial.md) · [Primera conversación](docs/tutorial/first-chat.md) · [API HTTP](docs/tutorial/http-apis.md) |
| **Conectar datos privados** | [Archivos](docs/adapters/file-adapter-guide.md) · [Almacenes vectoriales](docs/vector-stores/vector_store_integration_guide.md) · [SQL](docs/sql-retriever-architecture.md) · [Plantillas de intención](examples/intent-templates/) · [Introducción a los adaptadores](docs/adapters/adapters.md) |
| **Crear agentes** | [Herramientas MCP](docs/tutorial/mcp-tool-calling.md) · [Selección automática de habilidades](docs/tutorial/auto-skill-routing.md) · [A2A](docs/a2a-protocol.md) · [Creación de adaptadores](docs/adapters/adapter-creation.md) |
| **Tomar decisiones en tiempo real** | [Modelos de decisión](docs/adapters/decision-models.md) · [Selección automática de modelos](docs/adapters/auto-model-selection.md) · [Demostración de Triage Rush](examples/triage-rush-game/) · [Sentiment Pulse](examples/sentiment-pulse/) |
| **Desplegar en producción** | [Autenticación](docs/authentication.md) · [Seguimiento de costes](docs/token-usage-and-cost-tracking.md) · [Límites de solicitudes](docs/rate-limiting-architecture.md) · [Tolerancia a fallos](docs/fault-tolerance/fault-tolerance-architecture.md) |
| **Usar un cliente** | [OrbitChat](clients/orbitchat/) · [Voz en tiempo real](clients/realtime-voice/) · [SDK de Node.js](clients/node-api/) · [Ejemplo de la API en Python](examples/openai-compatible-api/chat_completions.py) |

Para entender cómo funciona ORBIT, pregunta a [DeepWiki](https://deepwiki.com/schmitech/orbit) «¿Cómo llega una solicitud de chat desde la API hasta un adaptador de recuperación de información?». Puedes seguir preguntando sobre el código. El [índice de documentación](docs/README.md) incluye instrucciones de instalación y guías de arquitectura.

## Cómo contribuir

Agradecemos las contribuciones, desde nuevos componentes de recuperación de información e integraciones con proveedores hasta guías de despliegue, pruebas, correcciones y documentación. Lee [CONTRIBUTING.md](CONTRIBUTING.md) y luego [abre una incidencia](https://github.com/schmitech/orbit/issues) o [inicia un debate](https://github.com/schmitech/orbit/discussions).

[Remsy Schmilinsky](https://www.linkedin.com/in/remsy/) se encarga del mantenimiento del proyecto.

## Licencia

ORBIT se distribuye bajo la [licencia Apache 2.0](LICENSE).
