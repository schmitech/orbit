# Sample Database Quick Start — Implementation Plan

## Summary

The README promises "ask questions across your databases", but the quick start
ends with "Say hello in one sentence". This plan makes the existing Docker quick
start answer a real question from a real SQL database, with no extra setup:

> **Which departments are over budget on payroll?**
>
> Engineering (133% of budget) and Sales (123%).

Everything runs inside the container on the user's own machine. It needs no
hosted demo or live server. A public browser sandbox is a separate project.

**Done when:** a new user runs the README's `docker run` command, opens
`http://localhost:5173`, picks the sample agent, and gets a correct answer from
SQL, without editing a file, creating a key, or opening the admin panel.

## What already exists

| Piece | Where | State |
| :--- | :--- | :--- |
| HR SQLite domain, 39 templates, 149 example questions | `examples/intent-templates/sql-intent-template/sqlite/hr/` | Committed |
| Data generator | `generate_hr_data.py` in the same directory | Works; 200 employees in under 1 second |
| Template-matching regression eval | `server/tests/intent_eval/` | Checked-in baseline: 148/149 top-1 |
| Read-only SQL guard and row cap | `server/retrievers/base/query_guard.py` | On by default |
| Per-flavor config resolver | `docker/runtime_profiles.py` | Loads only the two chat adapters today |

What is missing:

- `hr.db` is git-ignored, so neither a fresh clone nor the image has it.
- `docker/Dockerfile.flavor` does not copy `examples/`.
- `config/adapters/hr.yaml` has no counterpart in `install/default-config/`, and
  points at maintainer-specific models.
- The seed database has keys for only `simple-chat` and `simple-chat-with-files`.
- OrbitChat is generated in single-agent mode, with one adapter.

## Decisions

1. **Use HR on SQLite.** It is self-contained, easy to understand, and the only
   domain with a matching eval. No extra service is needed.
2. **Generate the data at every container start, outside the volume.** Use
   `--employees 200 --seed 42 --clean`, written to `config-runtime/`. Dates are
   relative to today, so "hired recently" questions do not go stale. Faker is
   already in the image through the `all` dependency profile.
3. **Add a separate agent; do not change the file-chat one.** Auto-routing from
   general chat would add another model decision that can fail in a first demo.
4. **Seed the demo key from a flavor-only script, not `orbit.db.default`.** That
   file also ships in the generic Docker image and the release tarball, where
   the sample adapter does not exist. Keys are stored as peppered hashes, so a
   script running in the container also hashes with the deployment's own pepper.
5. **The sample is off until it proves it works.** A failed check hides the
   sample. It never stops document chat from starting.
6. **Ship the demo first, SQL display second.** Showing the SQL matters for
   trust, but needs a server and UI change. The admin **Test Query** panel
   already shows the rendered query in the meantime.

## Phase 1 — The sample agent answers in Docker

### 1.1 Adapter config

Add `install/default-config/adapters/sample-hr.yaml`, a trimmed copy of
`config/adapters/hr.yaml`:

- `name: "sample-hr"`, `IntentSQLiteRetriever`, `adapter: "intent"`.
- `database: "/orbit/config-runtime/sample-hr.db"`.
- Keep `config` paths relative to `/orbit`, pointing at the HR domain and
  template files.
- Drop `allowed_models`, skills, autocomplete, and the realtime voice adapter.
- Keep `supports_threading`, `supports_charts`, and `supports_followup_rewrite`
  only if they work on `gemma4:e2b`.
- Set `clarification_enabled: false` at first, so the demo answers rather than
  asking a question back.
- Set `require_configured_embedding: true`, described below.

Do not add it to the default `adapters.yaml` import list. Non-Docker installs
would otherwise load an adapter whose database does not exist.

**Template collection name.** The retriever skips loading when the collection
already has templates, and reloads only if the vector *dimension* changed. Two
models with the same dimension would silently share vectors. The resolver
therefore sets `template_collection_name` to `sample_hr_<hash>`, where the hash
covers the embedding provider, embedding model, and template file contents. This
also picks up template changes after an upgrade, with no version to bump by hand.

**No embedding fallback.** If the configured provider fails, the retriever falls
back to Ollama and then indexes the templates, all inside `initialize()`. A check
that runs afterwards is too late: the wrong vectors are already stored. The
opt-in `require_configured_embedding` option (**implemented** in
`server/retrievers/base/intent_sql_base.py`) makes the adapter fail to load
instead. It rejects a provider that raises, one that reports failure without
raising, a client using a different model or Azure deployment, and a client that
fails a small test embedding (such as one with an invalid key). This happens before the vector
store is opened, so nothing is written. It is off by default, so other adapters
keep the fallback.

### 1.2 Resolver: `docker/runtime_profiles.py`

Split this into two steps so that the default is "no sample":

- **Always:** patch `sample-hr.yaml` with the profile's inference and embedding
  provider and model, and the collection name. Do not import it.
- **With `--enable-sample`**, run only after the checks in 1.4 pass: add the file
  to the adapter imports, and write the OrbitChat config in `mode: "multi"` with
  **Ask the sample database** first and **ORBIT Multimodal Chat** second.

Without the flag, the output matches today's single-agent setup.

### 1.3 Demo key and persona

The token is the fixed string `sample-hr`, so the README and OrbitChat can use
it. The admin create endpoint only generates random tokens. Generating one and
then renaming it would work, but is a manual step that cannot be reproduced.

Add `docker/sample_data.py` with a `seed` command that:

- Inserts the persona and a `sample-hr` key bound to the `sample-hr` adapter.
- Hashes with `hash_api_key_for_storage` from `api_key_service.py`, using the
  runtime config. Do not copy the hashing logic.
- Inserts both in one transaction, so a failure leaves neither behind. If the
  persona already exists, reuses it.
- Does nothing if that token already exists, whatever its state, and reports the
  state.

The entrypoint runs `seed` automatically **only when it creates a new
`orbit.db`**, so a key that an operator deletes stays deleted. Owners of existing
volumes opt in once:

```bash
docker exec orbit python /orbit/docker/sample_data.py seed
docker restart orbit
```

**If automatic seeding fails,** the entrypoint logs the error and continues, and
document chat starts without the sample. The next boot finds an existing
`orbit.db` and does not retry, because it cannot tell a failed seed from a key
deleted on purpose. Recovery is the same opt-in command. Print it when seeding
fails, and again on every boot where the sample is hidden because the key is
missing, which also covers a container killed between the copy and the seed.

Keep the persona under about 1,500 characters; the existing 14 KB HR prompt is
slow on a CPU model. Tell it to answer directly, use only the returned rows, show
a small table, and say the data is fictional.

This is a third publicly known key, but only in flavor images. The README command
binds to `127.0.0.1`; `docker/README.md` has `docker run` examples that bind to
all interfaces and should be changed to match.

### 1.4 Readiness check

`/health` cannot tell us the sample works: adapter preload failures are logged
and startup continues. Checking the key table for an active `sample-hr` row is
not enough either, because the key may be rotated, expired, or hashed with a
different pepper.

Add a `check` command to `docker/sample_data.py`. It runs after Ollama is ready
and **before** the ORBIT server starts, and passes only if:

1. `ApiKeyService.validate_api_key("sample-hr")` succeeds and resolves to the
   `sample-hr` adapter. This covers rotation, expiry, allowlists, and pepper.
2. The adapter, loaded through the server's own adapter loader, runs the payroll
   question through `diagnose_template_query`, selects
   `department_budget_utilization`, and returns six rows with only Engineering
   and Sales above 100%.
3. The template index is complete, as described below.

**Incomplete indexes.** The retriever skips loading when a collection holds *any*
vectors, and loading errors are logged rather than raised. An interrupted first
start, or a few failed embeddings, could therefore leave a partial index that is
reused forever. Before running the payroll question, `check` compares the stored
vector count with the number of entries the template file should produce. If they
differ, it calls the retriever's existing `reload_templates()`, which clears and
rebuilds the collection, and counts again. If they still differ, the check fails.
The next boot repeats the comparison, so a check killed by its time limit also
recovers.

The sample is not imported into the runtime config yet, and key validation rejects
a key whose adapter is not configured. The check therefore adds `sample-hr` to
its own in-memory copy of the config.

Running it first also embeds the 149 template examples before the server starts,
so the server reuses them. The check must exit fully first, so two processes
never have the Chroma directory open.

Entrypoint order:

1. Prepare `config-runtime/`; create and seed `orbit.db` if it is new.
2. Run the resolver without the sample. Start Ollama if needed.
3. Unless `ORBIT_SAMPLE_DATA=false`, generate the data and run `check` with a
   180-second limit.
4. If it passes, run the resolver with `--enable-sample` and add `sample-hr` to
   `ORBIT_ADAPTER_KEYS`. If not, print one clear warning and continue.
5. Start the ORBIT server and wait for `/health`.
6. If enabled, call `GET /admin/adapters/info` with `X-API-Key: sample-hr`.
   Despite the path, it needs only the API key, not an admin login. Unless it
   returns 200 with `adapter_name` equal to `sample-hr`, write the OrbitChat
   config without the sample.
7. Start OrbitChat. Print the sample question only if the sample is enabled.

**Known gap:** step 6 is a credential check. It proves the running server accepts
the key, not that its own copy of the adapter loaded. Step 3 makes that unlikely, since it uses the same
code, config, and stored vectors, and the server retries a failed load on the
next request. The release gate covers the full path.

**Timeouts.** Separately from the sample, adapters get up to 120 seconds to
preload while the entrypoint gives up after about 90. Raise that wait to 180
seconds, and the Dockerfile `HEALTHCHECK` start period to 360 seconds to cover
the check plus startup.

On cloud flavors the check makes a few small provider calls at every start.
Measure the cost and delay, and document `ORBIT_SAMPLE_DATA=false`.

### 1.5 Image, README, and docs

`docker/Dockerfile.flavor`: copy `docker/sample_data.py`, and only the HR
generator, schema, domain, and templates, to the same relative path under
`/orbit/examples/`.

Docs:

- Replace "Say hello" with the payroll question, using `api_key="sample-hr"` and
  `model="sample-hr"`.
- Show the expected answer under the command, so people who do not run it still
  see the point.
- List three follow-up questions, and link "connect your own data" next.
- Document the opt-in command for existing volumes.
- Correct `docs/tutorial/sql-database-sqlite.md`. It uses a directory that does
  not exist, a `--records` flag the generator does not have (`--employees` is
  correct), and a missing persona file.

### 1.6 Verification

No running server needed:

- [ ] Resolver, all five profiles: without `--enable-sample`, the output matches
      today's; with it, the adapter is imported with the profile's providers and
      listed in the UI.
- [ ] The collection name changes when the embedding provider, embedding model,
      or template file changes.
- [ ] `seed`: creates a usable key under default and custom peppers, and does not
      change an existing one. A forced failure on the second insert leaves
      neither the persona nor the key.
- [x] With `require_configured_embedding`, a failing provider or a model mismatch
      raises and writes nothing to Chroma. Without it, fallback works as today.
- [ ] `check` rebuilds a collection that has some but not all of its vectors, and
      fails if the rebuild is still incomplete.
- [ ] `check` rejects each of: missing, disabled, expired, and rotated keys, a
      changed pepper, a missing database, and the wrong template.
- [ ] `install/orbit.db.default` is unchanged.
- [ ] `server/tests/intent_eval/` still meets its baseline, with the paraphrase
      below added to the corpus but **not** to the template's examples.

Needs a local Docker build (no hosted server):

- [ ] **Failure isolation:** break the sample on purpose (remove its database;
      then use a bad embedding model for the sample only). Document chat still
      starts and answers, and the sample is not listed.
- [ ] **Failed start, then recovery, on one volume:** kill the container partway
      through indexing, then start it again. The index is rebuilt in full and the
      sample works. Repeat with an embedding provider that fails on the first
      start and works on the second.
- [ ] **Failed seed:** force `seed` to fail on a new volume. Document chat starts
      and the log shows the opt-in command. Running it and restarting enables the
      sample.
- [ ] A volume from 2.3.1 keeps its chats and shows no sample; after the opt-in
      command and a restart, the sample works.
- [ ] A deleted `sample-hr` key stays deleted after a restart.
- [ ] `ORBIT_SAMPLE_DATA=false` gives today's behavior.
- [ ] Record time from `docker run` to first answer, with and without the model
      download.

### 1.7 Release gate

Run four questions five times each on the `ollama` image, from empty volumes,
through the same chat API the README uses. All 20 must pass.

| Question | Expected template | Expected result |
| :--- | :--- | :--- |
| Which departments are over budget on payroll? | `department_budget_utilization` | Engineering 133%, Sales 123%, no others |
| Where are we spending more on staff than we planned? (paraphrase) | `department_budget_utilization` | Same |
| How many employees per department? | `count_employees_by_department` | Matches SQL on the generated database |
| What's the mean salary per department? | `average_salary_by_department` | Matches SQL on the generated database |

The payroll question is word for word one of the template's examples, so the
paraphrase is the real matching test. Do not add it to the template to make the
gate pass.

A correct-looking answer is not enough. Each run passes only if all three hold:

1. **The chat request used the template.** For `adapter="sample-hr"`, the
   expected template ID, and `outcome="executed"`,
   `orbit_intent_template_matches_total` rises by exactly one across that
   request. Over the same request, the `orbit_intent_rows_returned` histogram for
   that adapter and template rises by one in `_count`, and by the expected row
   count in `_sum` (six for the payroll question). Treat a series that does not
   exist yet as zero. Run requests one at a time.
2. **The row values are right.** `POST /admin/adapters/sample-hr/test-query` with the
   same question selects the same template and returns the rows computed directly
   from the database. This is a separate execution: check 1 proves the template and
   row count for the real chat request, and this one proves the values.
3. **The answer matches the rows**, including the figures. A model could guess
   the department names, but not the percentages.

Checks 1 and 2 need an admin login. Script the gate so every release can rerun it.

Then, by hand on the same image:

- [ ] **Browser:** open `http://localhost:5173`, pick the sample agent, and ask
      the payroll question. Check the answer and the metric.
- [ ] **SDK:** paste the README's Python example unchanged. Check the same.

Repeat the gate on every cloud flavor you publish. The `0.4` confidence threshold
was set with `nomic-embed-text`, and other embedding models score differently.

If `gemma4:e2b` fails on the answer, shorten the persona and the returned data
before considering a larger model. If matching fails, improve the templates
using other phrasings, and keep the paraphrase as a held-out test.

## Phase 2 — Show the SQL

Every answer from the sample agent should have a collapsed **View SQL** section.

- Attach the executed SQL and bound parameters to the result metadata in
  `server/retrievers/base/intent_sql_base.py`, where the query is rendered.
- Return it as structured response data. Do not ask the model to repeat the SQL:
  it can get it wrong, which defeats the purpose.
- Make it opt-in per adapter and off by default, because SQL exposes schema
  details and parameters can contain personal data.
- Render it in OrbitChat, then rebuild `clients/orbitchat/dist/`, which the image
  copies prebuilt.

**Open question:** how retrieval metadata should travel through streaming
responses to OrbitChat. Trace that path before estimating this phase.

## Phase 3 — Record and launch

- Record a 15–20 second GIF: run the command, ask the payroll question, open the
  SQL. Put it at the top of the README.
- Add a custom GitHub social preview image.
- Time the quick start on a machine that has never run ORBIT.
- Then post the Show HN.

## Out of scope

- A hosted sandbox.
- Pointing ORBIT at any database with no templates. That is the next project and
  the stronger launch story, but this quick start does not depend on it.
- Other sample domains or databases.

## Suggested order

1. Adapter config, resolver, and their tests (1.1, 1.2). The
   `require_configured_embedding` option is done.
2. `sample_data.py` seed and check commands, with tests (1.3, 1.4).
3. Image and entrypoint (1.4, 1.5), then the failure-isolation checks (1.6).
4. Release gate on the `ollama` image (1.7).
5. README and tutorial (1.5), only once the gate passes.
6. Gate the cloud flavors, then publish using `docker/FLAVOR_IMAGES_PLAYBOOK.md`.
7. Phase 2, then Phase 3.
