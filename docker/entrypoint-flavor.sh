#!/bin/bash
set -euo pipefail

# ═══════════════════════════════════════════════════════════════════════════
# ORBIT Flavor Image Entrypoint
# ═══════════════════════════════════════════════════════════════════════════
# Runs as PID 1 under tini (see Dockerfile.flavor ENTRYPOINT). Starts ORBIT,
# orbitchat, and (ollama/llamacpp flavors) the local model servers as supervised
# children; exits (and lets tini forward the signal to the group) as soon as
# any required process exits, so `docker stop`/a crash both terminate cleanly.
#
# Image capability marker: /orbit/.orbit-flavor lists the flavor baked in at
# build time and whether Ollama is bundled. A runtime ORBIT_PROFILE that
# needs Ollama on an image that doesn't bundle it is rejected before anything
# starts, rather than failing confusingly later.

echo "═══════════════════════════════════════════════════════════════════════════"
echo "  ORBIT (flavor image) - Starting"
echo "═══════════════════════════════════════════════════════════════════════════"

IMAGE_FLAVOR=""
IMAGE_HAS_OLLAMA="false"
IMAGE_LLAMACPP="none"
if [ -f /orbit/.orbit-flavor ]; then
    # shellcheck source=/dev/null
    source /orbit/.orbit-flavor
fi

ORBIT_PROFILE="${ORBIT_PROFILE:-$IMAGE_FLAVOR}"

if [ -z "$ORBIT_PROFILE" ]; then
    echo "Error: ORBIT_PROFILE is not set and the image has no baked-in default." >&2
    exit 1
fi

CONFIG_SOURCE_DIR="/orbit/config"
RUNTIME_CONFIG_DIR="/orbit/config-runtime"
ORBITCHAT_DIR="/orbit/orbitchat"
ORBITCHAT_CONFIG="$RUNTIME_CONFIG_DIR/orbitchat.yaml"

echo "Preparing runtime configuration in: $RUNTIME_CONFIG_DIR"
mkdir -p "$RUNTIME_CONFIG_DIR"
find "$RUNTIME_CONFIG_DIR" -mindepth 1 -delete
cp -a "$CONFIG_SOURCE_DIR/." "$RUNTIME_CONFIG_DIR/"

ORBIT_DB_FILE=/orbit/data/orbit.db

if [ ! -f "$ORBIT_DB_FILE" ]; then
    echo "Initializing database from bundled default seed"
    cp /orbit/orbit.db.default "$ORBIT_DB_FILE"
    chmod 660 "$ORBIT_DB_FILE"
fi

# Detect and remove a seeded/known-default admin row: either the bundled seed
# just copied in above, or (on an upgrade) a data volume from an older image
# that still carries the vulnerable ChangeMe!2026 admin. A new admin account
# is then created fresh on first boot using ORBIT_DEFAULT_ADMIN_PASSWORD.
ORBIT_ADMIN_RESET=0
if python3 -c "
import sqlite3, base64, hashlib, sys
conn = sqlite3.connect('$ORBIT_DB_FILE')
row = conn.execute(\"SELECT password FROM users WHERE username = 'admin'\").fetchone()
removed = False
if row:
    try:
        raw = base64.b64decode(row[0])
        salt, digest = raw[:16], raw[16:]
        if hashlib.pbkdf2_hmac('sha256', b'ChangeMe!2026', salt, 600000) == digest:
            conn.execute(\"DELETE FROM users WHERE username = 'admin'\")
            conn.commit()
            removed = True
    except Exception:
        pass
conn.close()
sys.exit(0 if removed else 1)
"; then
    ORBIT_ADMIN_RESET=1
fi

ORBIT_ADMIN_MISSING=0
if ! python3 -c "
import sqlite3, sys
conn = sqlite3.connect('$ORBIT_DB_FILE')
row = conn.execute(\"SELECT 1 FROM users WHERE username = 'admin'\").fetchone()
conn.close()
sys.exit(0 if row else 1)
"; then
    ORBIT_ADMIN_MISSING=1
fi

if { [ "$ORBIT_ADMIN_RESET" = "1" ] || [ "$ORBIT_ADMIN_MISSING" = "1" ]; } && [ -z "${ORBIT_DEFAULT_ADMIN_PASSWORD:-}" ]; then
    # Build a password that satisfies the default policy (upper/lower/digit/symbol);
    # secrets.token_urlsafe's alphabet has no guaranteed symbol character.
    ORBIT_DEFAULT_ADMIN_PASSWORD="$(python3 -c "
import secrets, string
pools = [string.ascii_uppercase, string.ascii_lowercase, string.digits, '!@#%^&*-_=+?']
alphabet = string.ascii_letters + string.digits + '!@#%^&*-_=+?'
chars = [secrets.choice(p) for p in pools] + [secrets.choice(alphabet) for _ in range(20)]
secrets.SystemRandom().shuffle(chars)
print(''.join(chars))
")"
    export ORBIT_DEFAULT_ADMIN_PASSWORD
    echo ""
    echo "Generated a one-time admin password for this deployment (not stored anywhere else):"
    echo "  username: admin"
    echo "  password: ${ORBIT_DEFAULT_ADMIN_PASSWORD}"
    echo ""
fi

# The server requires ORBIT_DEFAULT_ADMIN_PASSWORD to resolve to a non-empty
# value even when the admin account already exists and this value goes
# unused (restarts with an operator-managed admin password already in place).
if [ -z "${ORBIT_DEFAULT_ADMIN_PASSWORD:-}" ]; then
    export ORBIT_DEFAULT_ADMIN_PASSWORD="unused-$(python3 -c 'import secrets; print(secrets.token_hex(16))')"
fi

echo "Resolving profile: $ORBIT_PROFILE"
if ! python3 /orbit/docker/runtime_profiles.py \
        --profile "$ORBIT_PROFILE" \
        --config-dir "$RUNTIME_CONFIG_DIR" \
        --orbitchat-template "$ORBITCHAT_DIR/orbitchat.yaml.example" \
        --orbitchat-out "$ORBITCHAT_CONFIG"; then
    exit 1
fi

# Profile -> needs_ollama is re-derived here (not parsed from Python output) so
# a mismatched runtime override on a non-ollama image fails fast and loud.
case "$ORBIT_PROFILE" in
    ollama) PROFILE_NEEDS_OLLAMA="true" ;;
    openai|gemini|openrouter|cohere|llamacpp) PROFILE_NEEDS_OLLAMA="false" ;;
    *) echo "Error: unknown ORBIT_PROFILE '$ORBIT_PROFILE'" >&2; exit 1 ;;
esac

if [ "$PROFILE_NEEDS_OLLAMA" = "true" ] && [ "$IMAGE_HAS_OLLAMA" != "true" ]; then
    echo "Error: profile '$ORBIT_PROFILE' requires a bundled Ollama runtime, but this image does not include one." >&2
    echo "Pull schmitech/orbit-ollama instead, or select a profile this image supports." >&2
    exit 1
fi

if [ "$ORBIT_PROFILE" = "llamacpp" ] && [ "$IMAGE_LLAMACPP" = "none" ]; then
    echo "Error: profile 'llamacpp' requires a bundled llama.cpp runtime, but this image does not include one." >&2
    echo "Pull schmitech/orbit-llamacpp instead, or select a profile this image supports." >&2
    exit 1
fi

if [ "${ORBIT_ALLOW_DEFAULT_CREDENTIALS:-false}" != "true" ]; then
    echo ""
    echo "SECURITY WARNING:"
    echo "  This image includes the default database and API key for first-run convenience."
    echo "  Rotate the default API key/admin password before exposing ORBIT beyond localhost."
    echo "  Set ORBIT_ALLOW_DEFAULT_CREDENTIALS=true to acknowledge this warning."
    echo ""
fi

PIDS=()
NAMES=()

cleanup() {
    trap - TERM INT EXIT
    echo "Shutting down..."
    for pid in "${PIDS[@]}"; do
        kill -TERM "$pid" 2>/dev/null || true
    done
    wait 2>/dev/null || true
}
trap cleanup TERM INT EXIT

# ═══════════════════════════════════════════════════════════════════════════
# Ollama (ollama flavor only)
# ═══════════════════════════════════════════════════════════════════════════
if [ "$PROFILE_NEEDS_OLLAMA" = "true" ]; then
    echo "Starting local Ollama..."
    OLLAMA_HOST=127.0.0.1:11434 ollama serve > /orbit/logs/ollama.log 2>&1 &
    PIDS+=("$!"); NAMES+=("ollama")

    OLLAMA_URL="http://127.0.0.1:11434"
    RETRY_COUNT=0
    until curl -s "${OLLAMA_URL}/api/tags" > /dev/null 2>&1; do
        RETRY_COUNT=$((RETRY_COUNT + 1))
        if [ "$RETRY_COUNT" -ge 60 ]; then
            echo "Error: Ollama failed to become ready" >&2
            exit 1
        fi
        sleep 1
    done
    echo "Ollama is ready"

    # Must match docker/flavors/ollama.yaml's ollama_models.
    REQUIRED_OLLAMA_MODELS="${REQUIRED_OLLAMA_MODELS:-gemma4:e2b nomic-embed-text}"
    for model in $REQUIRED_OLLAMA_MODELS; do
        if ! ollama list 2>/dev/null | grep -q "^${model}"; then
            echo "Pulling Ollama model: $model"
            ollama pull "$model"
        else
            echo "Ollama model already present: $model"
        fi
    done
fi

# ═══════════════════════════════════════════════════════════════════════════
# llama.cpp (llamacpp flavor only)
# ═══════════════════════════════════════════════════════════════════════════
if [ "$ORBIT_PROFILE" = "llamacpp" ]; then
    # Override the URLs to run another GGUF model. Pinned to a revision so the
    # files can't change under a published image.
    GEMMA_REPO="https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/resolve/0314792d7f1f7e229411f620751375812bb9faf2"
    NOMIC_REPO="https://huggingface.co/nomic-ai/nomic-embed-text-v1.5-GGUF/resolve/0188c9bf409793f810680a5a431e7b899c46104c"
    LLAMACPP_MODEL_URL="${LLAMACPP_MODEL_URL:-$GEMMA_REPO/gemma-4-E2B-it-Q4_K_M.gguf}"
    LLAMACPP_MMPROJ_URL="${LLAMACPP_MMPROJ_URL-$GEMMA_REPO/mmproj-F16.gguf}"
    LLAMACPP_EMBEDDING_URL="$NOMIC_REPO/nomic-embed-text-v1.5.Q8_0.gguf"
    # Must match LLAMACPP_CTX in docker/runtime_profiles.py.
    LLAMACPP_CTX=16384

    fetch_gguf() {
        # Keyed by URL, since different repositories reuse names like mmproj-F16.gguf.
        GGUF_PATH="/orbit/models/$(printf '%s' "$1" | sha256sum | cut -c1-12)-$(basename "$1")"
        if [ -f "$GGUF_PATH" ]; then
            echo "Model already present: $(basename "$1")"
            return
        fi
        echo "Downloading model: $(basename "$1")"
        curl -fsSL --retry 5 -C - -o "$GGUF_PATH.part" "$1"
        mv "$GGUF_PATH.part" "$GGUF_PATH"
    }

    start_llama_server() {
        local name="$1" port="$2"; shift 2
        # Loopback only: these servers have no authentication.
        LD_LIBRARY_PATH=/opt/llama.cpp /opt/llama.cpp/llama-server \
            --host 127.0.0.1 --port "$port" --no-ui "$@" > "/orbit/logs/$name.log" 2>&1 &
        local pid=$!
        PIDS+=("$pid"); NAMES+=("$name")
        # /health answers 503 until the model is loaded.
        until curl -sf "http://127.0.0.1:$port/health" > /dev/null 2>&1; do
            if ! kill -0 "$pid" 2>/dev/null; then
                echo "Error: $name exited while loading its model" >&2
                tail -n 50 "/orbit/logs/$name.log" >&2
                exit 1
            fi
            sleep 1
        done
        echo "$name is ready"
    }

    fetch_gguf "$LLAMACPP_MODEL_URL"
    CHAT_ARGS=(--model "$GGUF_PATH" --ctx-size "$LLAMACPP_CTX" --reasoning off)
    if [ -n "$LLAMACPP_MMPROJ_URL" ]; then
        fetch_gguf "$LLAMACPP_MMPROJ_URL"
        CHAT_ARGS+=(--mmproj "$GGUF_PATH")
    fi
    fetch_gguf "$LLAMACPP_EMBEDDING_URL"

    echo "Starting llama.cpp ($IMAGE_LLAMACPP)..."
    start_llama_server llama-chat 8080 "${CHAT_ARGS[@]}"
    # An input has to fit in one physical batch, so size it to the model's context.
    start_llama_server llama-embedding 8081 --model "$GGUF_PATH" --embedding \
        --parallel 1 --ctx-size 2048 --batch-size 2048 --ubatch-size 2048
fi

# ═══════════════════════════════════════════════════════════════════════════
# ORBIT server
# ═══════════════════════════════════════════════════════════════════════════
echo "Starting ORBIT server..."
python /orbit/server/main.py --config "$RUNTIME_CONFIG_DIR/config.yaml" > /orbit/logs/orbit.log 2>&1 &
PIDS+=("$!"); NAMES+=("orbit")

RETRY_COUNT=0
until curl -sf http://127.0.0.1:3000/health > /dev/null 2>&1; do
    RETRY_COUNT=$((RETRY_COUNT + 1))
    if [ "$RETRY_COUNT" -ge 90 ]; then
        echo "Error: ORBIT server failed to become healthy" >&2
        echo "--- orbit.log (tail) ---"
        tail -n 100 /orbit/logs/orbit.log || true
        exit 1
    fi
    sleep 1
done
echo "ORBIT server is healthy"

# ═══════════════════════════════════════════════════════════════════════════
# orbitchat UI
# ═══════════════════════════════════════════════════════════════════════════
echo "Starting orbitchat..."
export ORBIT_ADAPTER_KEYS='{"simple-chat-with-files":"multimodal"}'
node "$ORBITCHAT_DIR/bin/orbitchat.js" --host 0.0.0.0 --port 5173 --config "$ORBITCHAT_CONFIG" \
    > /orbit/logs/orbitchat.log 2>&1 &
PIDS+=("$!"); NAMES+=("orbitchat")

echo ""
echo "═══════════════════════════════════════════════════════════════════════════"
echo "  ORBIT is ready"
echo "═══════════════════════════════════════════════════════════════════════════"
echo "  Profile:  $ORBIT_PROFILE"
echo "  API:      http://localhost:3000"
echo "  Chat UI:  http://localhost:5173"
echo "═══════════════════════════════════════════════════════════════════════════"
echo ""

# Wait for the first process (of any) to exit, then tear the rest down. This
# treats every listed process as required: none of them are expected to exit
# on their own during normal operation.
set +e
wait -n "${PIDS[@]}"
EXIT_CODE=$?
set -e

for i in "${!PIDS[@]}"; do
    if ! kill -0 "${PIDS[$i]}" 2>/dev/null; then
        echo "Process '${NAMES[$i]}' exited (code $EXIT_CODE)"
    fi
done

exit "$EXIT_CODE"
