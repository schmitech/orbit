# Manual/Integration Check: Cost Budgets and Webhook Alerts

Steps to verify that a cost budget sends a signed webhook when its spend passes
a threshold, only once per threshold and period, and what happens when the
webhook fails, the server stops, or a setting is unsafe. See
[Cost alerts](token-usage-and-cost-tracking.md#cost-alerts) for the settings and
the message format.

**Use a test deployment, not production.** The steps change a price, lower the
time between checks, allow a local webhook address and restart the server
several times. Step 13 undoes this.

You need a working chat adapter (`simple-chat` below) and the default SQLite
backend for the database queries. On PostgreSQL or MongoDB, run the same query
on the table or collection `cost_alert_deliveries`.

Use three shells, all in the repo root with the venv active:

```bash
source venv/bin/activate
```

- **Shell 1** runs the webhook receiver.
- **Shell 2** runs the server.
- **Shell 3** runs everything else.

## 1. Start a webhook receiver (shell 1)

It checks the signature like a real receiver should, prints one line per
request, and answers with the status in the file `/tmp/orbit-hook-status`
(`200` when there is none, `hang` to never answer).

```bash
cat > /tmp/orbit_hook.py <<'PY'
import hashlib, hmac, json, os, pathlib, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SECRET = os.environ["ORBIT_COST_ALERT_WEBHOOK_SECRET"].encode()
ANSWER = pathlib.Path("/tmp/orbit-hook-status")

class Hook(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        sent_at = self.headers["X-Orbit-Timestamp"]
        expected = "sha256=" + hmac.new(SECRET, sent_at.encode() + b"." + body, hashlib.sha256).hexdigest()
        valid = hmac.compare_digest(expected, self.headers["X-Orbit-Signature"]) and abs(time.time() - int(sent_at)) < 300
        alert = json.loads(body)
        answer = ANSWER.read_text().strip() if ANSWER.exists() else "200"
        print(f"signature={'ok' if valid else 'BAD'} rule={alert['rule_id']} threshold={alert['threshold_percent']} "
              f"passed={alert['thresholds_passed']} spend={alert['spend_usd']} "
              f"key={self.headers['Idempotency-Key'][:8]} answer={answer}", flush=True)
        if answer == "hang":
            time.sleep(120)
            return
        self.send_response(int(answer))
        self.end_headers()

    def log_message(self, *args):
        pass

ThreadingHTTPServer(("127.0.0.1", 9000), Hook).serve_forever()
PY

rm -f /tmp/orbit-hook-status
export ORBIT_COST_ALERT_WEBHOOK_SECRET="playbook-secret-0123456789"
python /tmp/orbit_hook.py
```

## 2. Configure a small budget (shell 3)

Keep copies of the files this changes:

```bash
cp config/config.yaml /tmp/config.yaml.bak
cp config/notifications.yaml /tmp/notifications.yaml.bak
cp config/pricing.yaml /tmp/pricing.yaml.bak
```

Replace `config/notifications.yaml`:

```bash
cat > config/notifications.yaml <<'YAML'
cost_alerts:
  enabled: true
  evaluation_interval_seconds: 10
  rules:
    - id: ${ORBIT_TEST_RULE}          # A new id starts without earlier alerts
      period: "day"
      budget_usd: 1
      thresholds_percent: [0.1, 100]
      transports: ["operations"]

notifications:
  transports:
    operations:
      type: "webhook"
      url: ${ORBIT_COST_ALERT_WEBHOOK_URL}
      signing_secret: ${ORBIT_COST_ALERT_WEBHOOK_SECRET}
      timeout_seconds: 10
      max_attempts: 3
      allow_insecure_http: true       # Only for this test
      allow_private_network: true     # Only for this test
YAML
```

Local models are priced at $0, so they never reach a budget. In
`config/pricing.yaml`, under `pricing.providers`, give the provider that your
adapter uses a high price, here Ollama:

```yaml
    ollama:
      "*": { input_per_1m: 100.0, output_per_1m: 100.0 }   # $1 per 10,000 tokens, only for this test
```

In `config/config.yaml`, turn on the audit log, because budgets read their spend
from it. The shipped file has it off. It stores every request and answer, so set
it back afterwards if you don't want that:

```yaml
internal_services:
  audit:
    enabled: true
```

If you upgraded with your own `config.yaml`, also check that its `import:` list has
`"notifications.yaml"`.

## 3. Start the server (shell 2)

```bash
export ORBIT_COST_ALERT_WEBHOOK_SECRET="playbook-secret-0123456789"
export ORBIT_COST_ALERT_WEBHOOK_URL="http://127.0.0.1:9000/hook/t0ken"
export ORBIT_TEST_RULE="first-test"
python server/main.py
```

**Expected** in `logs/orbit.log`:

```text
Cost alerts started: checking every 10 seconds, sending through operations
```

If `.env` sets one of these variables, its value wins over the exported one.

Then, in shell 3, sign in and define the helpers used below:

```bash
export ORBIT=http://localhost:3000
export TOKEN=$(curl -s $ORBIT/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"<admin password>"}' | python -c 'import json,sys; print(json.load(sys.stdin)["token"])')

chat() {
  curl -s $ORBIT/v1/chat -H 'Content-Type: application/json' -H 'X-API-Key: default-key' \
    -H "X-Session-ID: cost-alert-$RANDOM" \
    -d "{\"stream\": false, \"messages\": [{\"role\": \"user\", \"content\": \"$1\"}]}" > /dev/null
}
budgets() { curl -s $ORBIT/admin/observability/budgets -H "Authorization: Bearer $TOKEN" | python -m json.tool; }
deliveries() {
  sqlite3 -header -column orbit.db "SELECT rule_id, threshold_percent AS threshold, state, attempts,
    response_status AS status, error FROM cost_alert_deliveries ORDER BY changed_at"
}
```

## 4. Read the budget before spending anything

```bash
budgets
deliveries
```

**Expected:** `"enabled": true`, `"status": "ok"`, and `thresholds_passed: []` if
nothing was spent today. `deliveries` prints nothing. If today already has
spend, an alert may have been sent at once; that is correct.

## 5. Pass the first threshold

```bash
chat "Say hello in three words"
```

**Expected** within about 25 seconds (a check every 10, sending every 15) in
shell 1, one line with `signature=ok`, `rule=first-test` and `threshold=0.1`:

```text
signature=ok rule=first-test threshold=0.1 passed=[0.1] spend=0.3243 key=3f0c9a51 answer=200
```

`deliveries` shows the row as `delivered`, with 1 attempt and status 200. If the
answer cost more than $1, only `threshold=100.0` is sent and the row for 0.1 is
`coalesced`; that is correct, but skip step 7.

## 6. The same threshold is not sent again

```bash
chat "Say goodbye in three words"
sleep 30
```

**Expected:** no new line in shell 1, although `budgets` shows a higher
`spend_usd`.

## 7. Pass the next threshold

```bash
chat "Write a detailed 800-word story about a lighthouse"
```

Repeat it until `budgets` shows a `spend_usd` of 1 or more. A model that thinks
before it answers needs one or two messages, others up to ten.

**Expected:** one line with `threshold=100.0 passed=[0.1, 100.0]`.

## 8. A restart doesn't repeat alerts, and a jump sends only the highest

Stop the server with Ctrl+C and start it again in the same shell.

**Expected:** no new line in shell 1 for `first-test` within 30 seconds.

Now restart with a new rule. The spend of today already passes both thresholds,
so no chat is needed from here on:

```bash
export ORBIT_TEST_RULE="jump-test"
python server/main.py
```

**Expected:** exactly one line, `rule=jump-test threshold=100.0 passed=[0.1, 100.0]`.
`deliveries` shows 100 as `delivered` and 0.1 as `coalesced`, with 0 attempts.

## 9. Temporary failure: retry

```bash
echo 503 > /tmp/orbit-hook-status        # shell 3
```

Restart the server with `ORBIT_TEST_RULE="retry-test"`. After the first line in
shell 1, make the receiver work again:

```bash
echo 200 > /tmp/orbit-hook-status
```

**Expected:** a second line 30 to 45 seconds later, with the same `key` and
`signature=ok`. `deliveries` shows `delivered` with 2 attempts. The server log has:

```text
Cost alert … through 'operations' failed on attempt 1 (HTTP 503); next attempt at …
Cost alert … delivered through 'operations'
```

## 10. Permanent failure: give up

```bash
echo 403 > /tmp/orbit-hook-status
```

Restart with `ORBIT_TEST_RULE="dead-test"`.

**Expected:** one line in shell 1 and no retry. `deliveries` shows `dead`, 1
attempt, status 403 and `HTTP 403`. The log says `giving up`. The metrics show it
too:

```bash
curl -s $ORBIT/metrics -H "Authorization: Bearer $TOKEN" | grep '^orbit_cost' | grep -v _created
```

**Expected:** `orbit_cost_alert_deliveries_total{status="dead",transport="operations"} 1.0`,
a value for `orbit_cost_alert_last_dead_timestamp_seconds`, and
`orbit_cost_budget_evaluations_total{status="ok"}` going up between two calls.
Neither the URL (`t0ken`) nor the secret may appear, here or in the log:

```bash
grep -c -e 't0ken' -e 'playbook-secret' logs/orbit.log
```

**Expected:** `0`.

## 11. Stopping the server doesn't lose an alert

```bash
echo hang > /tmp/orbit-hook-status
```

Restart with `ORBIT_TEST_RULE="shutdown-test"`. As soon as its line appears in
shell 1, within 10 seconds, stop the server with Ctrl+C.

**Expected:** the server stops normally, and `deliveries` shows `retry` with
**0 attempts** and `interrupted by shutdown`: the interrupted attempt doesn't count.

```bash
echo 200 > /tmp/orbit-hook-status
```

Start the server again with the same rule. **Expected:** a line with the same
`key`, then `delivered` with 1 attempt.

## 12. Unsafe and invalid settings

Stop the server. For each row, make the change in shell 2 or in
`config/notifications.yaml`, start the server, and undo the change.

| Change | Expected |
|---|---|
| `allow_private_network: false` | Startup fails: `url has an address that is not allowed` |
| `ORBIT_COST_ALERT_WEBHOOK_URL=http://169.254.169.254/x` | Startup fails with the same message, although private addresses are allowed: cloud metadata addresses never are |
| `allow_insecure_http: false` | Startup fails: `url must be a complete https:// address` |
| `allow_insecure_http: ture` | Startup fails: `allow_insecure_http must be true or false` |
| `ORBIT_COST_ALERT_WEBHOOK_SECRET=short` | Startup fails: `signing_secret must have at least 16 characters` |
| A second `operations:` entry under `transports:` | Startup fails: `defined more than once: operations` |
| `allow_private_network: false`, a new `ORBIT_TEST_RULE` and `ORBIT_COST_ALERT_WEBHOOK_URL=http://localhost:9000/x` | The server starts, because a host name is only resolved when it is used. Nothing arrives in shell 1, and `deliveries` shows `retry` with `host name resolved to an address that is not allowed` |

No startup error may contain the URL or the secret. The alert of the last row is still
waiting: it arrives after you undo the change, at a later start.

**Several workers (optional).** Set `performance.workers: 2` in
`config/config.yaml` and start with a new `ORBIT_TEST_RULE`. **Expected:** the
log of each worker (`logs/orbit.log.worker<PID>`) has `Cost alerts started`, and shell 1
still shows exactly one line.

## 13. Clean up

Stop the server and the receiver, then:

```bash
cp /tmp/config.yaml.bak config/config.yaml
cp /tmp/notifications.yaml.bak config/notifications.yaml
cp /tmp/pricing.yaml.bak config/pricing.yaml
rm -f /tmp/orbit_hook.py /tmp/orbit-hook-status
unset ORBIT_TEST_RULE ORBIT_COST_ALERT_WEBHOOK_URL ORBIT_COST_ALERT_WEBHOOK_SECRET
```

The audit log keeps the test
requests with their high price; to remove the alerts as well:

```bash
sqlite3 orbit.db "DELETE FROM cost_alert_deliveries WHERE rule_id LIKE '%-test'"
```

## Troubleshooting

| Symptom | Likely cause |
|---------|--------------|
| No `Cost alerts started` line | `cost_alerts.enabled` is false, no active rule has `transports`, or `notifications.yaml` is missing from the `import:` list of `config.yaml`. |
| `Cost budgets are configured but cannot be evaluated` | `internal_services.audit.enabled` is false, as in the shipped `config.yaml`. The budgets endpoint then answers 503. |
| `spend_usd` stays 0 | The model is priced at $0 (all local ones are), or the rule's `filters` match nothing. If `requests_without_price` goes up, the model has no price at all. |
| The budget passed a threshold, but no alert arrives | Look at `deliveries`. No row: that threshold was already sent in this period under the same rule `id`. `retry` or `dead`: see its `error`. |
| `signature=BAD` | The receiver has another secret, changed the body before checking it, or its clock is more than 5 minutes off. |
| An alert arrives twice | The server stopped between sending it and storing the result. Both have the same `Idempotency-Key`. |
| `/metrics` shows no failure, but `deliveries` has a `dead` row | The server restarted since, or another worker sent it: each worker has its own metrics. |

## Unit tests

```bash
# From repo root, using the venv python:
venv/bin/python -m pytest server/tests/test_services/test_cost_alert_service.py -v
venv/bin/python -m pytest server/tests/test_services/test_cost_alert_scheduler.py -v
venv/bin/python -m pytest server/tests/test_services/test_webhook_alerts.py -v
venv/bin/python -m pytest server/tests/test_services/test_alert_delivery_store.py -v
```

Covers: settings and period boundaries, one alert per threshold with several
workers, ended periods, retries and shutdown, signatures, refused addresses,
redirects and changing DNS answers, and the storage on SQLite. The storage tests
also run on PostgreSQL and MongoDB when their `INTERNAL_SERVICES_*` variables are
set.
