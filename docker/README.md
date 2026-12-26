# ORBIT Docker Guide

## Flavor Images (Recommended: Pull and Run)

The fastest way to try ORBIT: no clone, no build, no Compose file. Each flavor
image bundles ORBIT, the orbitchat web UI, and a multimodal document-chat
setup (PDF, Word, Excel, images, Markdown) in one container.

| Flavor | `ORBIT_PROFILE` | Inference / Vision / Embeddings | Runtime credential |
| :--- | :--- | :--- | :--- |
| `schmitech/orbit-ollama` | `ollama` | Local Ollama (`gemma4:e2b` — chat + vision) | None |
| `schmitech/orbit-openai` | `openai` | OpenAI (`gpt-5.4-mini` / vision / embeddings) | `OPENAI_API_KEY` |
| `schmitech/orbit-gemini` | `gemini` | Gemini (`gemini-3.1-pro-preview` / vision / embeddings) | `GOOGLE_API_KEY` |
| `schmitech/orbit-openrouter` | `openrouter` | OpenRouter free models (chat / vision / embeddings) | `OPENROUTER_API_KEY` |
| `schmitech/orbit-cohere` | `cohere` | Cohere (`command-r7b-12-2024` / vision / embeddings) | `COHERE_API_KEY` |

Each cloud flavor uses the **same provider for chat, vision, and embeddings**
— one credential powers the entire multimodal stack, never a silent fallback
to a different provider or to local Ollama.

Each image is also published with a version tag (e.g.
`schmitech/orbit-ollama:2.4.1`) alongside `:latest`, if you want to pin to a
specific release.

```bash
# Local, no API key
docker pull schmitech/orbit-ollama:latest
docker run -d --name orbit -p 5173:5173 -p 3000:3000 \
  -v orbit-data:/orbit/data \
  -v orbit-models:/orbit/models \
  schmitech/orbit-ollama:latest
```

On Apple Silicon, if the Ollama flavor runs as `linux/amd64` under emulation,
file indexing may time out. For embeddings, run Ollama natively on macOS and
pull the same model with `ollama pull nomic-embed-text`. Copy the image's
`/orbit/config/embeddings.yaml`, set `embeddings.ollama.base_url` to
`http://host.docker.internal:11434` (or your host Ollama port), and mount the
edited file read-only at `/orbit/config/embeddings.yaml` when creating the
Orbit container. This changes only the embedding backend, not chat inference.

Cloud flavors read the API key from your shell. Replace the placeholder in the `export` line with your key, and keep `-e` followed by the variable **name**: `-e sk-...` does not work, and the container exits with `requires OPENAI_API_KEY to be set`. If that happens, run `docker rm -f orbit` before trying again.

```bash
# OpenAI
export OPENAI_API_KEY="your-api-key"
docker pull schmitech/orbit-openai:latest
docker run -d --name orbit -p 5173:5173 -p 3000:3000 \
  -e OPENAI_API_KEY \
  -v orbit-data:/orbit/data \
  schmitech/orbit-openai:latest
```

```bash
# Gemini
export GOOGLE_API_KEY="your-api-key"
docker pull schmitech/orbit-gemini:latest
docker run -d --name orbit -p 5173:5173 -p 3000:3000 \
  -e GOOGLE_API_KEY \
  -v orbit-data:/orbit/data \
  schmitech/orbit-gemini:latest
```

```bash
# OpenRouter (free models)
export OPENROUTER_API_KEY="your-api-key"
docker pull schmitech/orbit-openrouter:latest
docker run -d --name orbit -p 5173:5173 -p 3000:3000 \
  -e OPENROUTER_API_KEY \
  -v orbit-data:/orbit/data \
  schmitech/orbit-openrouter:latest
```

```bash
# Cohere
export COHERE_API_KEY="your-api-key"
docker pull schmitech/orbit-cohere:latest
docker run -d --name orbit -p 5173:5173 -p 3000:3000 \
  -e COHERE_API_KEY \
  -v orbit-data:/orbit/data \
  schmitech/orbit-cohere:latest
```

Open the chat UI at `http://localhost:5173`; the OpenAI-compatible API is at
`http://localhost:3000`. `docker pull` never needs, receives, or persists a
credential — only `docker run` does.

To sign in to the [admin dashboard](http://localhost:3000/admin), find the
generated username and password in the container log:

```bash
docker logs orbit | grep -A3 "one-time admin password"
```

```text
Generated a one-time admin password for this deployment (not stored anywhere else):
  username: admin
  password: <generated password>
```

Save it: removing the container deletes its log, while the admin account stays in the `orbit-data` volume.

For a terminal-only smoke test, install `orbit-cli` on the host and use the
bundled `multimodal` API key:

```bash
npm install -g @schmitech/orbit-cli@latest
orbit-chat --url http://localhost:3000 --key multimodal --health
orbit-chat --url http://localhost:3000 --key multimodal \
  "Describe how to upload a document"
```

Use `orbitchat` below when you want the browser UI instead.

- `orbit-data` persists the ORBIT database, uploaded files, and logs.
- `orbit-models` (ollama flavor only) persists downloaded Ollama models so
  they aren't re-pulled on restart.
- Two chat adapters are exposed, each with its own API key in the bundled
  default database: `simple-chat` (`default-key`) for plain chat, and
  `simple-chat-with-files` (`multimodal`) for chat plus
  PDF/Word/Excel/image/Markdown Q&A. STT/TTS are not wired up in these images yet.
- Runtime provider wiring is resolved by `docker/runtime_profiles.py`
  from `install/default-config/`, the single source of truth — see
  [`docs/docker-bundle-plan.md`](../docs/docker-bundle-plan.md) for the
  design.

**Security:** these images ship a default database and API key for first-run
convenience. On first boot, the container generates a random admin password and
prints it once to the container log (see above) — it is not baked into the image.
Set `ORBIT_DEFAULT_ADMIN_PASSWORD` to supply your own instead, and rotate
the default API key before exposing ORBIT beyond localhost. Set
`ORBIT_ALLOW_DEFAULT_CREDENTIALS=true` to silence the startup warning once you've
done so.

**Building/publishing these images** (maintainers) — see
[Building and Publishing Flavor Images](#building-and-publishing-flavor-images)
below.

---

## Advanced: Docker Compose / Lean Server Image

The rest of this guide covers the profile-less server-only image
(`docker/Dockerfile`, published as `schmitech/orbit:basic`) run via
docker-compose with Ollama in a separate container. Use this path if you want
Ollama, the vector store, or other datasources split into their own
containers, or you're building a custom targeted config image. It does not
include orbitchat or the bundled multimodal setup — those are the flavor
images above.

## Architecture

```
docker-compose.yml
├── ollama        (official ollama/ollama image, port 11434)
├── ollama-init   (one-shot: pulls smollm2 + nomic-embed-text models)
└── orbit         (lean Python server image, port 3000)
```

- **Ollama** runs in its own container with a persistent volume for models
- **ORBIT server** is a lean Python image (no Ollama, no Node.js bundled)
- **orbitchat** is installed separately on the host via `npm install -g orbitchat`

## What's Included

- **ORBIT server** with core functionality
- **simple-chat adapter** - a conversational chatbot adapter
- **Ollama** (separate container) with auto-pulled models:
  - **smollm2** - chat/inference model (ultra-fast, ~1.2GB)
  - **nomic-embed-text** - embeddings model
- **Default database** - pre-configured so no API key creation needed
- **Default configuration** - optimized for quick start
- **Automatic GPU/CPU detection** - selects optimal preset at runtime

No external API keys or cloud services required!

## Prerequisites

- **Docker** (version 20.10 or higher) with **Docker Compose** v2
- **4GB+ RAM** available for Docker
- **3GB+ disk space** for images and models
- **Node.js** (optional, for orbitchat web interface)

## Quick Start

You can run ORBIT with Docker in two ways:

| Option | Use when |
|--------|----------|
| **Docker Compose** (below) | You want Ollama + models + ORBIT in one go (recommended). |
| **Pre-built image only** | You already have Ollama on the host or elsewhere; you only need the ORBIT server. |

### 1. Start the Services (Docker Compose)

```bash
cd docker
docker compose up -d
```

This starts three containers:
- **ollama** - LLM inference server (port 11434)
- **ollama-init** - pulls required models then exits
- **orbit** - ORBIT API server (port 3000)

To use a different host port for ORBIT, set `ORBIT_PORT` before starting:

```bash
ORBIT_PORT=3001 docker compose up -d
```

### 2. Verify Everything is Running

```bash
# Check container status
docker compose ps
```

You should see `ollama` and `orbit` as healthy, and `ollama-init` as exited (0).

```bash
# Test the health endpoint
curl http://localhost:3000/health

# Verify models are available
curl http://localhost:11434/api/tags
```

### 3. Connect a chat client (Optional)

For a terminal workflow, install `orbit-cli` on the host and use the bundled
`default-key`:

```bash
npm install -g @schmitech/orbit-cli@latest
orbit-chat --url http://localhost:3000 --key default-key --health
orbit-chat --url http://localhost:3000 --key default-key "Hello, what is 2+2?"
```

Omit the message to use the interactive REPL. For a browser-based client,
install and run orbitchat:

```bash
npm install -g orbitchat
ORBIT_ADAPTER_KEYS='{"simple-chat":"default-key"}' orbitchat
```

Then open `http://localhost:5173` in your browser.

### 4. Test the API

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: default-key' \
  -H 'X-Session-ID: test-session' \
  -d '{
    "messages": [
      {"role": "user", "content": "Hello, what is 2+2?"}
    ],
    "stream": false
  }'
```

### Option B: Pre-built Image (Single Container)

To run only the ORBIT server from Docker Hub with Ollama running on your host:

```bash
docker pull schmitech/orbit:basic
docker run -d --name orbit-basic \
  --add-host=host.docker.internal:host-gateway \
  -e OLLAMA_HOST=host.docker.internal:11434 \
  -p 3000:3000 \
  schmitech/orbit:basic
```

The image does not include Ollama or models. The server listens on port 3000
and needs an LLM backend to handle chat:

- **Ollama in another container or remote:** set `OLLAMA_HOST` to that address (e.g. `ollama:11434` or `http://your-ollama-host:11434`).
- **Non-Ollama targeted image:** set `ORBIT_WAIT_FOR_OLLAMA=false` only if your config has no Ollama dependency and you need to bypass the readiness check explicitly.

The `basic` image includes the **simple-chat** adapter only. For the full stack (Ollama + model pull + ORBIT), use Docker Compose (Option A above).

## GPU Mode (NVIDIA)

To enable NVIDIA GPU acceleration for Ollama:

```bash
cd docker
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
```

This requires:
- NVIDIA GPU with compatible drivers
- [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html) installed

The ORBIT server automatically detects the GPU and selects the appropriate preset (`smollm2-1.7b-gpu` vs `smollm2-1.7b-cpu`).

You can also force a specific preset:

```bash
# In docker-compose.yml, change the orbit service environment:
environment:
  - ORBIT_PRESET=smollm2-1.7b-gpu
```

## Configuration

### Environment Variables

Set these in `docker-compose.yml` under the `orbit` service:

- `ORBIT_PRESET` - Override GPU auto-detection (default: `auto`)
  - `auto` - detect GPU and select appropriate preset
  - `smollm2-1.7b-gpu` - force GPU preset
  - `smollm2-1.7b-cpu` - force CPU preset
  - Any preset name from `ollama.yaml`
- `ORBIT_PORT` - Host port exposed by Docker Compose for the ORBIT API (default: `3000`)
- `OLLAMA_HOST` - Ollama service address (default: `ollama:11434`)
  - Use host:port such as `ollama:11434`; `http://` and `https://` URLs are also accepted.
  - Use `host.docker.internal:11434` to reach an Ollama server running on the Docker host.
- `ORBIT_DEFAULT_ADMIN_PASSWORD` - Admin password for CLI access (default: randomly generated on first boot and printed once to the container log)
- `ORBIT_ALLOW_DEFAULT_CREDENTIALS` - Set to `true` to acknowledge and silence the startup warning about the bundled default database/API key.
  - Leave unset for the warning to print on each start.
  - Rotate the default API key/admin password before exposing ORBIT beyond localhost.

### Persistent Data

Docker-compose volumes are configured by default:

- `ollama-data` - Ollama models (persists across restarts, no re-download)
- `orbit-data` - ORBIT application data and HuggingFace cache
- `orbit-logs` - ORBIT server logs

Models are only pulled once by `ollama-init`. Subsequent `docker compose down && docker compose up -d` will reuse cached models.

## Using the CLI

Run CLI commands inside the `orbit-server` container:

```bash
# Login as admin
docker exec -it orbit-server python /orbit/bin/orbit.py login --username admin

# Create an API key
docker exec -it orbit-server python /orbit/bin/orbit.py key create \
  --adapter simple-chat \
  --name "Default Key" \
  --prompt-name "Default Prompt" \
  --prompt-text "You are a helpful assistant. Be concise and friendly."

# List API keys
docker exec -it orbit-server python /orbit/bin/orbit.py key list

# Check server status
docker exec -it orbit-server python /orbit/bin/orbit.py status
```

The CLI supports both `--prompt-text` (direct string) and `--prompt-file` (file path).

## API Examples

### Basic Chat Request

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: default-key' \
  -H 'X-Session-ID: my-session' \
  -d '{
    "messages": [
      {"role": "user", "content": "Explain quantum computing in simple terms"}
    ],
    "stream": false
  }'
```

### Streaming Response

```bash
curl -X POST http://localhost:3000/v1/chat \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: default-key' \
  -H 'X-Session-ID: my-session' \
  -d '{
    "messages": [
      {"role": "user", "content": "Tell me a short story"}
    ],
    "stream": true
  }' \
  --no-buffer
```

## Stopping the Services

```bash
cd docker

# Stop all containers
docker compose down

# Stop and remove volumes (deletes models and data)
docker compose down -v
```

## Troubleshooting

### Services Won't Start

Check the logs:
```bash
docker compose logs           # All services
docker compose logs orbit     # ORBIT server only
docker compose logs ollama    # Ollama only
```

### Port Already in Use

Change ports in `docker-compose.yml`:
```yaml
services:
  orbit:
    ports:
      - "3001:3000"   # Use host port 3001 instead
  ollama:
    ports:
      - "11435:11434" # Use host port 11435 instead
```

### Out of Memory

Increase Docker's memory limit in Docker Desktop settings, or ensure at least 4GB RAM is available.

### Models Not Available

The `ollama-init` service pulls models on first start. Check its logs:
```bash
docker compose logs ollama-init
```

If it failed, you can manually pull models:
```bash
docker exec orbit-ollama ollama pull smollm2
docker exec orbit-ollama ollama pull nomic-embed-text:latest
```

### ORBIT Can't Connect to Ollama

Ensure the `ollama` service is healthy:
```bash
docker compose ps
curl http://localhost:11434/api/tags
```

The ORBIT entrypoint waits for Ollama to be ready, but if Ollama takes too long to start, try restarting:
```bash
docker compose restart orbit
```

## Building and Publishing Flavor Images

`docker/publish-flavor.sh` builds and publishes the pull-and-run flavor
images (`docker/Dockerfile.flavor`) described above. Unlike `publish.sh`
below, it only builds from the current checkout — `clients/orbitchat/dist`
isn't part of the release tarball yet, so build orbitchat first.

Updating these images after a code change? Follow
[`docker/FLAVOR_IMAGES_PLAYBOOK.md`](FLAVOR_IMAGES_PLAYBOOK.md) for the full
rebuild → test → version-bump → publish → verify checklist.

```bash
cd clients/orbitchat && npm ci && npm run build && cd ../..

cd docker
chmod +x publish-flavor.sh

# Build one flavor
./publish-flavor.sh --build --flavor ollama --tag 1.0.0

# Build all three
./publish-flavor.sh --build --all-flavors --tag 1.0.0

# Build and push to Docker Hub
./publish-flavor.sh --publish --flavor openai --tag 1.0.0
./publish-flavor.sh --publish --all-flavors --tag 1.0.0
```

Each flavor publishes to its own repository (`schmitech/orbit-ollama`,
`schmitech/orbit-openai`, `schmitech/orbit-gemini`, `schmitech/orbit-openrouter`,
`schmitech/orbit-cohere`) with both `:latest` and the given version tag.
`--flavor ollama` builds with `INCLUDE_OLLAMA=true` (bundles the Ollama
runtime); `openai`/`gemini`/`openrouter`/`cohere` build without it, so a
runtime `ORBIT_PROFILE=ollama` override is rejected on those images.

## Building and Publishing the Lean Server Image

### Prerequisites for Building

- **Docker** (version 20.10 or higher)
- **Git** (to clone the repository)
- **Docker Hub account** (if publishing)
- **4GB+ disk space** (for the build process - no models bundled in image)

### Build the Image

By default, `publish.sh` builds the Docker image from the latest stable release
tarball on GitHub, not from the current checkout. This keeps production images
aligned with released ORBIT code.

```bash
cd docker
chmod +x publish.sh

# Build from the latest stable release tarball
./publish.sh --build

# Build from a specific stable release tarball
./publish.sh --build --tag v2.4.1

# Build a targeted OpenAI image from release v2.4.1 with custom config
./publish.sh --build --tag 2.4.1-openai --config-dir ../deploy/openai

# Build and publish to Docker Hub
./publish.sh --publish

# Build and publish the default Ollama/basic image with version tags
./publish.sh --publish --tag v2.4.1

# Build and publish a targeted OpenAI image
./publish.sh --publish --tag 2.4.1-openai --config-dir ../deploy/openai
```

The build creates a lean server-only image with no Ollama, no Node.js, and no
bundled models. When you use Docker Compose, models are pulled by the
`ollama-init` service.

For development or release testing only, you can opt into local sources:

```bash
# Build from a local release-style tarball generated from this checkout
./publish.sh --build --source local-tarball --tag v2.4.1

# Build directly from this checkout
./publish.sh --build --source checkout
```

### Targeted Config Builds

Use `--config-dir` to build deployment-specific images for different providers,
adapters, models, or datasources. The directory is copied over `/orbit/config`
after the default Docker config, so matching files replace the image defaults
and new files are added.

Example config overlay:

```text
deploy/openai/
├── config.yaml
├── adapters.yaml
├── inference.yaml
└── adapters/
    ├── passthrough.yaml
    └── file.yaml
```

Example targeted images:

```bash
./publish.sh --build --tag 2.4.1-openai --config-dir ../deploy/openai
./publish.sh --build --tag 2.4.1-gemini --config-dir ../deploy/gemini
./publish.sh --build --tag 2.4.1-ollama --config-dir ../deploy/ollama
```

For release builds, tags like `2.4.1-openai` automatically resolve the source
tarball from release `v2.4.1`. Use `--release-tag v2.4.1` when you want to be
explicit.

Custom config builds require `--tag` and do not update the generic `latest` or
`basic` tags. They create the targeted tag, such as
`schmitech/orbit:2.4.1-openai`, plus the compatibility tag
`schmitech/orbit:basic-2.4.1-openai`.

### Runtime Environment Variables

Do not bake API keys or datasource passwords into the Docker image. Targeted
images should include provider/model/datasource configuration only; secrets are
supplied at runtime through Docker environment variables, an env file, Compose
secrets, Kubernetes Secrets, or your deployment platform's secret manager.

Example env file:

```env
ORBIT_DEFAULT_ADMIN_PASSWORD=change-this-admin-password
OPENAI_API_KEY=sk-...
GOOGLE_API_KEY=...
DATASOURCE_QDRANT_API_KEY=...
DATASOURCE_POSTGRES_PASSWORD=...
```

Run a targeted image with those values:

```bash
docker pull schmitech/orbit:2.4.1-openai
docker run -d --name orbit-2.4.1-openai \
  --env-file ./orbit.env \
  -p 3000:3000 \
  schmitech/orbit:2.4.1-openai
```

Single variables can also be passed directly:

```bash
docker run -d --name orbit-2.4.1-openai \
  -e ORBIT_DEFAULT_ADMIN_PASSWORD="change-this-admin-password" \
  -e OPENAI_API_KEY="$OPENAI_API_KEY" \
  -p 3000:3000 \
  schmitech/orbit:2.4.1-openai
```

If `ORBIT_DEFAULT_ADMIN_PASSWORD` isn't set, the container generates a random
admin password on first boot and prints it once to the container log. Set the
variable yourself to supply your own instead.

Advanced builds can override the runtime user and CUDA wheel channel:

```bash
docker build -f docker/Dockerfile .. \
  --build-arg UID="$(id -u)" \
  --build-arg GID="$(id -g)" \
  --build-arg CUDA_VER=cu121
```

### Build Script Options

```bash
./publish.sh --build              # Build the Docker image
./publish.sh --build --tag v2.4.1  # Build from a specific release tarball
./publish.sh --build --tag 2.4.1-openai --config-dir ../deploy/openai
./publish.sh --publish            # Build and push to Docker Hub
./publish.sh --publish --tag v2.4.1  # Build, push, and tag default image
./publish.sh --publish --tag 2.4.1-openai --config-dir ../deploy/openai
./publish.sh --build --source checkout  # Development/testing only
./publish.sh --help               # Show help
```

### Troubleshooting the Build

**Build fails with missing config files:**
```bash
ls install/default-config/ollama.yaml
ls install/default-config/inference.yaml
ls install/orbit.db.default
```

**Docker build runs out of memory:** Increase Docker's memory limit to at least 4GB.

## Next Steps

Once you're comfortable with the basic setup, you can:
1. Explore the full ORBIT capabilities with additional adapters
2. Customize the configuration for your needs
3. Add more Ollama models by editing the `ollama-init` command
4. Integrate with your applications using the API

For more information, see the main [README.md](../README.md).
