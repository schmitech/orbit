# Performance Testing for Orbit Inference Server

This directory contains comprehensive performance testing tools for the Orbit Inference Server, designed to test the system under various load conditions and identify performance bottlenecks.

## 🚀 Overview

The performance testing suite includes:

- **Locust-based load testing** - Web-based and command-line load testing
- **Advanced Python performance tests** - Custom scenarios and detailed metrics
- **Multiple test scenarios** - Health checks, chat endpoints, admin operations, and more
- **Comprehensive reporting** - CSV exports, HTML reports, and real-time metrics
- **Rate limiting & throttling simulation** - Targeted tests for rate limit and quota behaviour

## 📋 Prerequisites

### 1. Install Dependencies

First, ensure you have the development dependencies installed:

```bash
# From the project root
pip install -r install/requirements.txt --profile development
```

Or install Locust directly:

```bash
pip install locust
```

### 2. Server Setup

Ensure your Orbit Inference Server is running and accessible. The tests default to `http://localhost:3000`.

### 3. Rate Limits

The default `config/config.yaml` allows 60 requests per minute per IP, even with
an API key, so a load test from one machine mostly measures the rate limiter.
For capacity tests, raise or disable `security.rate_limiting` in the **test**
server's config, and check that `security.throttling` quotas are high enough.
The Python tools print a warning when more than 1% of requests get a 429.

### 4. Credentials

- **Chat requests** need an API key (`--api-key`).
- **Admin-only endpoints**, which include `/health/ready`, `/health/adapters` and
  `/health/system`, need an admin bearer token: set `ORBIT_PERF_ADMIN_TOKEN` or
  pass `--admin-token`. Without one, the tools skip these endpoints.

When running `locust` directly, set `ORBIT_PERF_API_KEY` and
`ORBIT_PERF_ADMIN_TOKEN` in the environment.

### 5. Mock LLM (Recommended)

`mock_llm.py` is an OpenAI-compatible server that replies with filler text at a
fixed speed. It makes load tests free and repeatable, and shows ORBIT's own
overhead instead of the LLM provider's latency.

```bash
# First token after 0.5s, then 40 tokens/s, 200 tokens per reply
python mock_llm.py --ttft 0.5 --tokens-per-second 40 --tokens 200

# Return HTTP 500 for 5% of requests
python mock_llm.py --error-rate 0.05
```

It listens on port 1234, the default for ORBIT's `lmstudio` provider. In the test
server's config, set `inference.lmstudio.enabled: true` and give the adapter under
test `inference_provider: "lmstudio"` (and remove its `model` override, if any).
The mock prints its expected reply time at startup; anything above that in your
results is overhead from ORBIT, including retrieval. Adapters that need meaningful
LLM output (e.g. to extract query parameters) won't behave realistically.

The mock only replaces the adapter's own LLM. Other providers are still called, and
may cost money or add latency: embeddings, rerankers, and the skill router. For a
plain chat test, set `skill_routing.auto_detect: false` in the test server's config.

`perf_server.yaml` is a ready-made ORBIT config for this setup: one chat adapter on
the mock LLM, its own database and logs under `results/server/`, and rate limiting,
quotas and skill routing turned off. From the project root:

```bash
python server/tests/perf/mock_llm.py
python server/main.py --config server/tests/perf/perf_server.yaml
```

Then log in to that server, create an API key for the `perf-chat` adapter, and put it
in a copy of `load_test_config.sample.json`.

### 6. Warm-Up

The first chat request after a server start can take much longer than the rest
(13s against 1s in one run) while clients and indexes are set up. Use
`--warmup 1` with `multi_user_load_test.py`, or it will distort the maximum and p99.

## 🧪 Test Scenarios

### Basic Load Testing (Locust)

The main Locust test file (`locustfile.py`) includes three user types:

1. **OrbitInferenceServerUser** - General user performing various operations
2. **HealthCheckUser** - Dedicated health monitoring user
3. **ChatUser** - Chat-focused user for testing chat endpoints

### Advanced Test Scenarios

The `advanced_performance_test.py` script provides these scenarios:

- **Health** - Focused health check testing
- **Chat** - Chat endpoint performance testing
- **Mixed** - Mixed endpoint testing (default)
- **Burst** - Burst load pattern testing
- **Ramp** - Gradually increasing load testing

## 🏃‍♂️ Running Tests

### Option 1: Locust Web Interface

Start Locust with the web interface:

```bash
cd server/tests/perf
locust -f locustfile.py --host=http://localhost:3000
```

Then open your browser to `http://localhost:8089` to configure and run tests.

### Option 2: Command Line Locust

Run Locust in headless mode:

```bash
cd server/tests/perf
locust -f locustfile.py --host=http://localhost:3000 --users 20 --spawn-rate 5 --run-time 5m --headless
```

### Option 3: Shell Script Runner

Use the provided shell script for different scenarios:

```bash
cd server/tests/perf
chmod +x run_performance_tests.sh

# Basic test
./run_performance_tests.sh --scenario basic --users 10 --run-time 5m

# Stress test
./run_performance_tests.sh --scenario stress --users 50 --run-time 10m

# Health check focused
./run_performance_tests.sh --scenario health --users 20 --run-time 3m

# Chat endpoint focused
./run_performance_tests.sh --scenario chat --api-key YOUR_API_KEY --users 15 --run-time 5m

# Admin endpoints focused
./run_performance_tests.sh --scenario admin --admin-token YOUR_ADMIN_TOKEN --users 10 --run-time 5m

# Endurance test
./run_performance_tests.sh --scenario endurance --users 25 --run-time 30m
```

### Option 4: Advanced Python Script

Use the advanced performance test script for custom scenarios:

```bash
cd server/tests/perf

# Mixed load test
python advanced_performance_test.py --scenario mixed --duration 120 --rps 20

# Burst load test
python advanced_performance_test.py --scenario burst --burst-size 100 --burst-count 10

# Ramp load test
python advanced_performance_test.py --scenario ramp --start-rps 1 --end-rps 50 --duration 60

# Chat endpoint test (requires API key)
python advanced_performance_test.py --scenario chat --duration 300 --rps 10 --api-key YOUR_API_KEY
```

Except for `burst`, requests start on a fixed schedule even if earlier ones haven't
finished, so a slow server doesn't reduce the load. "Offered Load" is the rate
requests were sent at; "Requests/Second" also counts the time spent waiting for the
last responses. If you see "Too many open files", raise the limit with `ulimit -n 4096`.

### Option 5: Memray Leak Profiling

Use `memray_leak_test.py` when you want to profile allocations in the server
process while driving one of the existing advanced performance scenarios. This
is intentionally separate from the normal runners because memray adds profiling
overhead and writes larger binary/HTML artifacts.

```bash
cd server/tests/perf

# Profile the server during a lightweight mixed workload
python memray_leak_test.py --scenario mixed --duration 120 --rps 5

# Profile authenticated chat traffic
python memray_leak_test.py \
  --scenario chat \
  --duration 300 \
  --rps 2 \
  --api-key YOUR_API_KEY
```

The script starts `server/main.py` through memray, waits for `/health`, runs the
selected workload, gracefully stops the server, and writes reports under
`server/tests/perf/results/memray/`:

- `orbit_memray.bin` - raw memray capture
- `memray_summary.txt` and `memray_stats.txt` - terminal summaries
- `memray_peak_flamegraph.html` - peak allocation flamegraph
- `memray_leaks_flamegraph.html` and `memray_leaks_table.html` - allocations
  still live at process exit
- `server.log` and `workload_summary.txt` - run context

### Option 6: Multi-User Load Test (Multiple Adapters/API Keys)

`multi_user_load_test.py` simulates many concurrent "users" hitting **different
adapters** with **different API keys** at once — the shape of real multi-tenant
traffic — instead of a single key firing a fixed RPS. Use it to see how the
server behaves under volume (latency, error rate, and whether it stays up) on
a given hardware/environment configuration.

#### 1. Generate a config

`gen_load_config.py` builds a config JSON from an OrbitChat client's real
adapter keys and metadata (`clients/orbitchat/.env.local` +
`clients/orbitchat/orbitchat.yaml`):

```bash
cd server/tests/perf
python gen_load_config.py \
  --env-file ../../../clients/orbitchat/.env.local \
  --client-yaml ../../../clients/orbitchat/orbitchat.yaml \
  --host http://localhost:3000 \
  --out load_test_config.json
```

Media/voice adapters (image/video/audio generation, transcription, realtime
voice) are excluded by default since they don't fit a text chat load test —
pass `--include-all` to keep them. Adapters with a missing or placeholder key
are skipped and logged. The generated file contains real API keys — it's
gitignored, don't commit it.

Alternatively, copy `load_test_config.sample.json` and fill in real keys by
hand; it documents the schema (`host`, `endpoint`, `default_prompts`, and a
list of `adapters` each with `id`, `name`, `api_key`, `weight`, `prompts`).

#### 2. Run a load test

Each virtual user loops: pick a weighted-random adapter → pick a random
prompt for it → send a chat request → pause for a random "think time" →
repeat.

```bash
# Constant load: 20 concurrent users for 2 minutes, ramping in at 2 users/sec
python multi_user_load_test.py --config load_test_config.json --users 20 --spawn-rate 2 --duration 120

# Streaming, with time-to-first-token measured
python multi_user_load_test.py --config load_test_config.json --users 20 --stream

# Staged ramp to find the breaking point: 10 users for 60s, then 50 for 120s, then 100 for 180s.
# Ramp time between stages (governed by --spawn-rate) is added on top of each stage's duration,
# so each stage is always held at its full target user count for the documented number of seconds.
python multi_user_load_test.py --config load_test_config.json --stages "10:60,50:120,100:180"

# Restrict to specific adapters
python multi_user_load_test.py --config load_test_config.json --adapters qa-sql,hr-db-chatbot --users 15
```

#### Pass/fail checks and baselines

```bash
# Fail if p95 is over 3s, p95 time to first token is over 0.5s, or over 1% of requests fail
python multi_user_load_test.py --config load_test_config.json --users 20 --stream --warmup 1 \
  --max-p95 3 --max-ttft-p95 0.5 --max-error-rate 1

# Fail if results are more than 20% worse than an earlier run
python multi_user_load_test.py --config load_test_config.json --users 20 --stream --warmup 1 \
  --baseline results/multi_user_load_<timestamp>.json --max-regression 20
```

Checks apply to the overall results, not to each stage. A baseline must come from a run
with the same load settings, and should come from the same machine. `--max-regression`
covers median and p95 latency, p95 time to first token, and requests/second; the error
rate may rise by at most 1 percentage point. Latency changes under 10ms are ignored.

| Exit code | Meaning |
|-----------|---------|
| 0 | Passed |
| 1 | A check failed, or no request succeeded |
| 2 | Bad arguments, or a baseline that can't be compared |
| 130 | Interrupted; partial results were saved |

#### Reading the output

Console output shows periodic status lines during the run, then an overall
summary and a **per-adapter breakdown** (requests, success rate, p50/p95/p99
latency, RPS per adapter) — so you can see whether one adapter degrades
faster than others. With `--stages`, a **per-stage breakdown** shows the same
metrics for each user count, leaving out requests sent while ramping up. When `--stream` is used, mean/p95 time-to-first-token is
also reported. Results are written to `results/multi_user_load_<timestamp>.csv`
(including `adapter`, `first_token_time` and `stage` columns), with matching HTML and JSON
reports.

Interrupting with Ctrl+C stops all workers and still generates a report from
whatever results were collected.

### Option 7: Rate Limiting & Throttling Simulation

`rate_limit_simulation.py` is a focused simulation tool for verifying rate limiting and throttling behaviour. Unlike the general load tests it fires targeted traffic patterns and surfaces rate limit headers, quota counters, and throttle delays in real time.

#### Prerequisites

Rate limiting requires Redis and must be enabled in `config/config.yaml`:

```yaml
internal_services:
  redis:
    enabled: true

security:
  rate_limiting:
    enabled: true       # required for all modes

  throttling:
    enabled: true       # required for --mode throttle and exhaust
```

Throttle and exhaust modes also require a valid API key:

```bash
# List existing keys
./bin/orbit.sh keys list

# Or create one
./bin/orbit.sh keys create --name "test-key"
```

#### Modes

| Mode | What it tests | Needs API key? |
|------|---------------|---------------|
| `burst` | Sends requests as fast as possible to trigger the per-minute hard limit | No |
| `sustained` | Steady RPS over time — confirms the window resets after 60s | No |
| `random` | Random delays between requests — exercises boundary conditions | No |
| `throttle` | Observes progressive delays as quota usage climbs toward the limit | Yes |
| `exhaust` | Runs until daily or monthly quota is exceeded | Yes |

#### Examples

```bash
cd server/tests/perf

# Burst — expect green ✓ for the first 60 requests, then ⚠ 429s
python rate_limit_simulation.py --mode burst --requests 80

# Sustained at 2 RPS for 2 minutes — confirms window reset at 60s
python rate_limit_simulation.py --mode sustained --rps 2 --duration 120

# Random delays — exercises window-boundary edge cases
python rate_limit_simulation.py --mode random --requests 50

# Throttle — watch delays climb from 0ms → 5000ms as quota fills
python rate_limit_simulation.py --mode throttle --api-key <key> --requests 200

# Quota exhaustion — runs until daily/monthly limit is hit
python rate_limit_simulation.py --mode exhaust --api-key <key>

# Target a specific endpoint or remote server
python rate_limit_simulation.py --mode burst --url http://my-server:3000 --endpoint /health --method GET

# Suppress per-request output, show summary only
python rate_limit_simulation.py --mode burst --requests 100 --quiet
```

#### Reading the output

Each request line shows:

```
[12:34:56.789] ✓ Request #  1 | Status: 200 | Time:  142.3ms | Remaining: 59/60
[12:34:56.812] ✓ Request #  2 | Status: 200 | Time:   98.1ms | Remaining: 58/60 | Delay: 0ms | Daily: 9998
[12:34:57.001] ⚠ Request # 61 | Status: 429 | Time:   12.4ms | Retry-After: 60s
```

| Symbol | Meaning |
|--------|---------|
| `✓` green | Request allowed (200) |
| `⚠` yellow | Rate limited or quota exceeded (429) |
| `✗` red | Connection error or unexpected failure |

At the end of every run a summary is printed:

```
============================================================
SIMULATION SUMMARY
============================================================
Total Requests:      80
Successful (200):    60
Rate Limited (429):  20 (25.0%)
Quota Exceeded:      0 (0.0%)
Failed (other):      0
Avg Response Time:   115.2ms

Rate limiting triggered at request #61
============================================================
```

For throttle/exhaust runs a second section shows:

```
----------------------------------------
THROTTLE STATISTICS
----------------------------------------
Throttled Requests:  45 (22.5%)
Avg Throttle Delay:  387.4ms
Max Throttle Delay:  3200ms
Throttling started:  Request #141
```

#### Troubleshooting

| Symptom | Likely cause |
|---------|-------------|
| All `✓`, no 429s after burst | `security.rate_limiting.enabled: false` in config |
| All `✗` connection errors | Server not running or wrong `--url` |
| No `Delay:` column in throttle mode | `security.throttling.enabled: false` or no API key passed |
| 429s with `quota_exceeded` immediately | Quota already exhausted — reset with `orbit quota reset --key <key> --period daily` |

Stop any server already listening on the target `--base-url` before running the
script; otherwise the workload could hit the wrong process. If your config uses
a non-default port, pass the matching URL with `--base-url`.

If you see this message:

```text
http://127.0.0.1:3000/health is already reachable. Stop the existing server or choose a config/base URL with a free port before profiling.
```

it means something is already responding on port `3000`. The script stops at
that point because it profiles only the server process it starts itself; if it
continued, the workload might hit an existing unprofiled server and produce a
misleading memray report.

You can either stop the existing server:

```bash
# From the project root
./bin/orbit.sh stop

cd server/tests/perf
python memray_leak_test.py --scenario mixed --duration 120 --rps 5
```

or run the profiled server on a different port. The `--base-url` value must
match the port in the config file passed with `--config`:

```bash
cd server/tests/perf
python memray_leak_test.py \
  --config ../../../config/config-memray.yaml \
  --base-url http://127.0.0.1:3001 \
  --scenario mixed \
  --duration 120 \
  --rps 5
```

To see what is using port `3000`:

```bash
lsof -i :3000
```

For focused leak hunts in `server/inference`, keep `performance.workers: 1` in
the active server config. Memray reports are per process; multiple uvicorn
workers split allocations across processes and make attribution harder. If you
prefer a manual command, use the configured app factory rather than the bare
global app:

```bash
cd server
OIS_CONFIG_PATH=../config/config.yaml \
  python -m memray run --native -o output.bin \
  -m uvicorn main:create_app --factory --host 0.0.0.0 --port 3000
```

Then drive traffic from another shell with Locust or
`advanced_performance_test.py`, stop the server, and generate leak views:

```bash
python -m memray flamegraph --leaks output.bin
python -m memray table --leaks output.bin
python -m memray summary output.bin
```

## 📊 Understanding Results

### Locust Results

Locust provides real-time metrics including:
- **Response Time** - Min, max, mean, and percentiles
- **Requests per Second** - Current and average throughput
- **Failure Rate** - Percentage of failed requests
- **User Count** - Active and total users

### Advanced Script Results

The advanced script generates:
- **CSV Reports** - Detailed request-by-request data
- **HTML Reports** - Visual performance summaries
- **Console Output** - Real-time test progress and final summary

### Key Metrics to Monitor

1. **Response Time Percentiles**
   - P95: 95% of requests complete within this time
   - P99: 99% of requests complete within this time

2. **Throughput**
   - Requests per second (RPS)
   - Total requests processed

3. **Error Rates**
   - Success rate percentage
   - Common error types and frequencies

4. **Resource Utilization**
   - CPU and memory usage during tests
   - Database connection pool status

## 🔧 Configuration

### Locust Configuration

Edit `locust.conf` to customize default settings:

```ini
# Basic configuration
host = http://localhost:3000
users = 10
spawn-rate = 2
run-time = 5m

# Output settings
csv = locust_results
html = locust_report.html
```

### Test Parameters

Adjust test parameters based on your server capacity:

- **Users**: Start with 10-20, increase gradually
- **Spawn Rate**: How quickly to add users (2-5 users/second recommended)
- **Run Time**: 5-10 minutes for basic tests, 30+ minutes for endurance tests
- **RPS**: Start with 10-20, increase based on server performance

## 🚨 Best Practices

### 1. Start Small
- Begin with low user counts and RPS
- Gradually increase load to find breaking points
- Monitor server resources during tests

### 2. Test Realistic Scenarios
- Test the endpoints your application actually uses
- Include authentication if required
- Test with realistic data sizes

### 3. Monitor Server Health
- Watch CPU, memory, and disk usage
- Monitor database connection pools
- Check for memory leaks or resource exhaustion

### 4. Baseline Testing
- Run tests before and after changes
- Document performance baselines
- Track performance regression over time

## 🐛 Troubleshooting

### Common Issues

1. **Connection Refused**
   - Ensure server is running
   - Check host and port configuration
   - Verify firewall settings

2. **Authentication Errors**
   - Provide valid API key for protected endpoints
   - Check API key permissions
   - Verify authentication configuration

3. **High Failure Rates**
   - Reduce load (users/RPS)
   - Check server logs for errors
   - Monitor server resource usage

4. **Slow Response Times**
   - Check database performance
   - Monitor external service dependencies
   - Review server configuration

### Debug Mode

Enable logging in Locust:

```bash
locust -f locustfile.py --host=http://localhost:3000 --loglevel=DEBUG
```

## 📈 Performance Optimization

### Server-Side Optimizations

1. **Database Tuning**
   - Optimize database queries
   - Use connection pooling
   - Implement caching strategies

2. **Async Processing**
   - Use async/await for I/O operations
   - Implement background task queues
   - Optimize thread pool configurations

3. **Resource Management**
   - Monitor memory usage
   - Optimize garbage collection
   - Use efficient data structures

### Client-Side Optimizations

1. **Request Batching**
   - Group related requests
   - Use bulk operations where possible
   - Implement request deduplication

2. **Connection Reuse**
   - Use persistent connections
   - Implement connection pooling
   - Minimize connection overhead

## 🔄 Continuous Performance Testing

### Integration with CI/CD

Add performance tests to your CI/CD pipeline:

```yaml
# Example GitHub Actions workflow
- name: Run Performance Tests
  run: |
    cd server/tests/perf
    python multi_user_load_test.py --config load_test_config.json --users 20 --duration 60 \
      --stream --warmup 1 --max-p95 3 --max-error-rate 1
```

### Automated Monitoring

Set up automated performance monitoring:

```bash
# Daily performance check
0 2 * * * cd /path/to/orbit/server/tests/perf && ./run_performance_tests.sh --scenario health --users 5 --run-time 10m
```

## 📚 Additional Resources

- [Locust Documentation](https://docs.locust.io/)
- [FastAPI Performance Best Practices](https://fastapi.tiangolo.com/tutorial/performance/)
- [Python Async Performance](https://docs.python.org/3/library/asyncio.html)

## 🤝 Contributing

Run the unit tests for these tools from `server/` (no ORBIT server needed):

```bash
../venv/bin/python -m pytest tests/perf
```

To add new test scenarios or improve existing tests:

1. Follow the existing code structure
2. Add comprehensive error handling
3. Include detailed documentation
4. Test with various server configurations
5. Update this README with new features

## 📄 License

This performance testing suite is part of the Orbit project and follows the same license terms.
