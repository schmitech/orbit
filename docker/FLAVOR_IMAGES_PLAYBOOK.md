# Flavor Images Update Playbook

Step-by-step checklist for updating `schmitech/orbit-ollama`,
`schmitech/orbit-openai`, `schmitech/orbit-gemini`,
`schmitech/orbit-openrouter`, `schmitech/orbit-cohere`,
`schmitech/orbit-llamacpp` after a code or config change. Only `:latest` is published: older versions are not kept, because of
frequent security fixes. See [`docker/README.md`](README.md) for the full flag/option
reference and [`docs/docker-bundle-plan.md`](../docs/docker-bundle-plan.md)
for the design. Prerequisite: `docker login` to the `schmitech` Docker Hub
account (Docker Desktop's stored credentials work).

## 1. Decide if a flavor rebuild is actually needed

Rebuild when you changed any of:

- `server/`, `bin/` (ORBIT code)
- `install/default-config/` (canonical config — the resolver's source of truth)
- `docker/runtime_profiles.py`, `docker/flavors/*.yaml`, `docker/entrypoint-flavor.sh`, `docker/Dockerfile.flavor`
- `clients/orbitchat/` (UI code)

You do **not** need a flavor rebuild for changes to `docker/Dockerfile`,
`docker/docker-entrypoint.sh`, `docker/publish.sh`, or `docker/compose/*` —
those belong to the separate lean server-only image.

## 2. Export a clean build context and build orbitchat in it

Build from a clean export of `HEAD`, not from your checkout: Vite bakes
`clients/orbitchat/.env.local` (and `orbitchat.yaml`) into the UI bundle, which
would publish your local auth settings. Commit anything you want in the images
first; uncommitted changes are not exported.

`docker/Dockerfile.flavor` copies the **prebuilt** `clients/orbitchat/dist/`,
which is not in git, so build it in every new export. (The root `dist/` is the
ORBIT release tarball, not the UI.)

```bash
# From the repository root
export CTX="$(mktemp -d)"
git archive HEAD | tar -x -C "$CTX"
(cd "$CTX/clients/orbitchat" && npm ci && npm run build)
```

Keep using the same shell: the steps below need `$CTX`.

## 3. Run the resolver unit tests

Fast, catches profile/config regressions before spending time on a Docker build.

```bash
python -m pytest docker/tests/ -q
python -m ruff check docker/
```

## 4. Build one flavor locally and smoke-test it

Always test at least one flavor end-to-end before publishing — a clean
server start is not proof the chat path works (see the enabled-flag bug
history in `docs/docker-bundle-plan.md`). `openai` is the cheapest to
iterate on (no Ollama binary/model pull).

```bash
cd "$CTX/docker"
docker build -f Dockerfile.flavor \
  --build-arg ORBIT_FLAVOR=openai --build-arg INCLUDE_OLLAMA=false \
  -t orbit-flavor-test:openai ..

docker rm -f orbit-flavor-test 2>/dev/null
docker run -d --name orbit-flavor-test -p 13000:3000 -p 15173:5173 \
  -e OPENAI_API_KEY="$OPENAI_API_KEY" \
  orbit-flavor-test:openai

# Wait for health, then check the log for an actual failure vs. false-positive success
until curl -sf http://localhost:13000/health >/dev/null 2>&1 || \
      [ "$(docker inspect -f '{{.State.Status}}' orbit-flavor-test 2>/dev/null)" != "running" ]; do
  sleep 2
done
docker exec orbit-flavor-test grep -A3 "CONFIGURATION WARNING" /orbit/logs/orbit.log || echo "no registry warnings — good"
```

**Prove the chat path actually works** (not just that the container started):

```bash
curl -s -X POST http://localhost:13000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: multimodal' \
  -H 'X-Session-ID: playbook-smoke-test' \
  -d '{"messages":[{"role":"user","content":"hello"}]}'
```

With a real API key you should get a real reply. With a placeholder/invalid
key you should still get a **provider-level** error (e.g. an OpenAI auth
error) — if you instead see `"No service registered for inference with
provider ..."`, the resolver isn't enabling that provider and something in
step 1 broke it; do not publish until this is fixed.

If you changed the ollama flavor specifically (inference.yaml, ollama.yaml
presets, or the gemma4 model choice), also build and run it at least once —
the model pull adds several GB/minutes, so it's fine to skip this for
changes clearly scoped to the other flavors.

```bash
docker build -f Dockerfile.flavor \
  --build-arg ORBIT_FLAVOR=ollama --build-arg INCLUDE_OLLAMA=true \
  -t orbit-flavor-test:ollama ..

docker rm -f orbit-flavor-test 2>/dev/null
docker run -d --name orbit-flavor-test -p 13000:3000 -p 15173:5173 \
  -v orbit-flavor-test-models:/orbit/models \
  orbit-flavor-test:ollama
```

Repeat the same health-check and chat-completion checks as above (no
`X-API-Key`/API-key env var needed — the ollama flavor requires no
credential), then clean up:

```bash
docker rm -f orbit-flavor-test 2>/dev/null
docker rmi orbit-flavor-test:ollama 2>/dev/null
docker volume rm orbit-flavor-test-models 2>/dev/null
```

```bash
docker rm -f orbit-flavor-test 2>/dev/null
docker rmi orbit-flavor-test:openai 2>/dev/null
```

## 5. Build and publish all flavors

Leave out `--tag`, so that only `:latest` is pushed:

```bash
cd "$CTX/docker"
./publish-flavor.sh --publish --all-flavors
```

This builds every flavor except `llamacpp-cuda` (see below) and replaces
`:latest` in each repository. The images share most of their layers: about
4.6 GB in common, plus 2.7 GB for `ollama`'s runtime. To update a single flavor
only:

```bash
./publish-flavor.sh --publish --flavor gemini
```

### The CUDA image

`llamacpp-cuda` is left out of `--all-flavors` because it has to be tested on a
machine with an NVIDIA GPU, the NVIDIA driver and the NVIDIA Container Toolkit
(a cloud GPU VM works). There, do step 2, then:

```bash
cd "$CTX/docker"
./publish-flavor.sh --build --flavor llamacpp-cuda
docker run -d --name orbit-flavor-test --gpus all -p 13000:3000 -p 15173:5173 \
  -v orbit-flavor-test-models:/orbit/models \
  schmitech/orbit-llamacpp-cuda:latest
```

Run the health and chat checks from step 4, then confirm the GPU is really used,
because llama.cpp silently falls back to the CPU: `nvidia-smi` on the host must
list `llama-server` with a few GB of memory. Publish it with
`./publish-flavor.sh --publish --flavor llamacpp-cuda`.

## 6. Verify what's actually live

Local build success doesn't confirm the push landed — pull it back down:

```bash
for repo in orbit-ollama orbit-openai orbit-gemini orbit-openrouter orbit-cohere orbit-llamacpp; do
  docker pull "schmitech/${repo}:latest"
done
```

> **Always brace the variable: `${repo}`, never `$repo:latest`.** In zsh,
> `:l` after a parameter is a history-style modifier (lowercase), so
> `schmitech/$repo:latest` expands to `schmitech/orbit-geminiatest` — a
> different, silently auto-created repository. This has already produced
> stray `orbit-*atest` repos on Docker Hub and, worse, `docker build -t` /
> `docker push` loops that appeared to succeed while the real repository kept
> serving a months-old image. Prefer `publish-flavor.sh` (which braces
> correctly) over hand-rolled `for` loops for exactly this reason.

Confirm the pulled image actually contains the exported commit rather than a
cached layer or a mis-tagged build — compare a file that changes most releases:

```bash
shasum "$CTX/server/admin/admin_panel.js"
docker run --rm --entrypoint sh "schmitech/orbit-gemini:latest" \
  -c 'shasum /orbit/server/admin/admin_panel.js'
```

Then do a clean pull-and-run exactly as documented in the main
[`README.md`](../README.md) quick start, from a directory without this
repository checked out, to confirm the published image works the way a new
user would experience it.

## 7. Record the change

Note the image refresh in your release notes / changelog if the project
keeps one. There's no separate "flavor images changelog" — these ride along
with the main ORBIT version.

## Known gap

`publish-flavor.sh` only builds from the tree it is run in — it does not
support `--source release`/`local-tarball` like `docker/publish.sh` does,
because `utils/scripts/build-tarball.sh` doesn't currently package
`clients/orbitchat/`. If you need to publish a flavor image from a tagged
release, use the tag instead of `HEAD` in step 2's `git archive`.
