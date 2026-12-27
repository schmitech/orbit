#!/usr/bin/env python3
"""
Advanced Performance Test Script for Orbit Inference Server

This script provides more sophisticated performance testing capabilities including:
- Custom test scenarios
- Detailed metrics collection
- Performance regression testing
- Load pattern simulation
- Resource monitoring

Usage:
    python advanced_performance_test.py --scenario stress --users 100 --duration 10m
"""

import argparse
import asyncio
import aiohttp
import time
import statistics
import csv
import os
import json
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import datetime, UTC
from typing import Any, Optional
import threading
from dataclasses import dataclass
from pathlib import Path


@dataclass
class TestResult:
    """Data class for storing test results."""
    __test__ = False  # not a pytest test class

    endpoint: str
    method: str
    status_code: int
    response_time: float
    timestamp: float
    success: bool
    error_message: Optional[str] = None
    rate_limited: bool = False
    rate_limit: Optional[int] = None
    rate_remaining: Optional[int] = None
    adapter: Optional[str] = None
    first_token_time: Optional[float] = None
    stage: Optional[int] = None  # 1-based; None while ramping


def describe_exception(exc: BaseException) -> str:
    """Name the exception type: str(TimeoutError()) alone is an empty string."""
    message = str(exc)
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def response_error(status: int, body: bytes) -> Optional[str]:
    """Return an error message for a non-streaming response, or None on success.

    /v1/chat can report a failure as HTTP 200 with an "error" field.
    """
    if not 200 <= status < 400:
        return body.decode("utf-8", errors="ignore")[:500] or f"HTTP {status}"
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    if isinstance(payload, dict) and payload.get("error"):
        return str(payload["error"])[:500]
    return None


def chat_response_error(status: int, body: bytes) -> Optional[str]:
    """Like response_error, but also require a chat reply with non-empty text.

    Handles both the OpenAI format (/v1/chat/completions) and ORBIT's own (/v1/chat).
    """
    error = response_error(status, body)
    if error:
        return error
    try:
        payload = json.loads(body)
    except ValueError:
        return "Chat response is not valid JSON"
    try:
        content = payload["choices"][0]["message"]["content"] if "choices" in payload else payload["response"]
    except (KeyError, IndexError, TypeError):
        content = None
    if not isinstance(content, str) or not content.strip():
        return "Chat response has no content"
    return None


def print_warnings(summary: dict[str, Any], results: list[TestResult]):
    """Print the rate limiting warning and the most common errors, if any."""
    if summary.get("rate_limit_rate", 0) > 1:
        print(f"\n⚠️  {summary['rate_limit_rate']:.1f}% of requests were rate limited (429). These results measure "
              "the rate limiter, not server capacity.\n   For a capacity test, raise or disable "
              "security.rate_limiting in the test server's config.yaml.")

    errors = Counter((r.adapter, r.status_code, (r.error_message or "")[:200])
                     for r in results if not r.success)
    if errors:
        print("\nMost common errors:")
        for (adapter, status, message), count in errors.most_common(5):
            print(f"  {count}x {f'[{adapter}] ' if adapter else ''}HTTP {status}: {message}")


class PerformanceMetrics:
    """Collects and analyzes performance metrics."""
    
    def __init__(self):
        self.results: list[TestResult] = []
        self.start_time = time.time()
        self.end_time: Optional[float] = None
        self.offered_rps: Optional[float] = None
        self.interrupted = False
        self.lock = threading.Lock()
    
    def add_result(self, result: TestResult):
        """Add a test result to the metrics."""
        with self.lock:
            self.results.append(result)
    
    def finish(self):
        """Mark the end of the run so later summaries don't keep counting time."""
        self.end_time = time.time()

    def get_summary(self) -> dict[str, Any]:
        """Generate a summary of all test results.

        failed_requests excludes 429s, which are counted in rate_limited_requests.
        Response times cover successful requests only.
        """
        if not self.results:
            return {}

        total = len(self.results)
        response_times = [r.response_time for r in self.results if r.success]
        rate_limited = sum(1 for r in self.results if r.rate_limited)
        duration = (self.end_time or time.time()) - self.start_time

        return {
            "total_requests": total,
            "successful_requests": len(response_times),
            "failed_requests": total - len(response_times) - rate_limited,
            "rate_limited_requests": rate_limited,
            "success_rate": len(response_times) / total * 100,
            "rate_limit_rate": rate_limited / total * 100,
            "response_time_stats": self._stats(response_times),
            "first_token_stats": self._stats([r.first_token_time for r in self.results
                                              if r.success and r.first_token_time is not None]),
            "requests_per_second": total / duration if duration > 0 else 0.0,
            "test_duration": duration
        }

    def _stats(self, times: list[float]) -> dict[str, float]:
        if not times:
            return {}
        return {
            "min": min(times),
            "max": max(times),
            "mean": statistics.mean(times),
            "median": statistics.median(times),
            "p95": self._percentile(times, 95),
            "p99": self._percentile(times, 99)
        }

    def _percentile(self, data: list[float], percentile: int) -> float:
        """Calculate the nth percentile of a dataset."""
        if not data:
            return 0.0
        sorted_data = sorted(data)
        index = (percentile / 100) * (len(sorted_data) - 1)
        if index.is_integer():
            return sorted_data[int(index)]
        else:
            lower = sorted_data[int(index)]
            upper = sorted_data[int(index) + 1]
            return lower + (upper - lower) * (index - int(index))
    
    def export_csv(self, filename: str):
        """Export results to CSV file."""
        with open(filename, 'w', newline='') as csvfile:
            fieldnames = ['timestamp', 'endpoint', 'method', 'status_code', 'response_time',
                         'success', 'rate_limited', 'rate_limit', 'rate_remaining', 'error_message',
                         'adapter', 'first_token_time', 'stage']
            writer = csv.DictWriter(csvfile, fieldnames=fieldnames)

            writer.writeheader()
            for result in self.results:
                writer.writerow({
                    'timestamp': datetime.fromtimestamp(result.timestamp).isoformat(),
                    'endpoint': result.endpoint,
                    'method': result.method,
                    'status_code': result.status_code,
                    'response_time': result.response_time,
                    'success': result.success,
                    'rate_limited': result.rate_limited,
                    'rate_limit': result.rate_limit or '',
                    'rate_remaining': result.rate_remaining or '',
                    'error_message': result.error_message or '',
                    'adapter': result.adapter or '',
                    'first_token_time': result.first_token_time if result.first_token_time is not None else '',
                    'stage': result.stage if result.stage is not None else ''
                })


class LoadGenerator:
    """Generates different types of load patterns."""

    def __init__(self, base_url: str, api_key: Optional[str] = None,
                 admin_token: Optional[str] = None):
        self.base_url = base_url.rstrip('/')
        self.api_key = api_key
        self.admin_token = admin_token
        self.session: Optional[aiohttp.ClientSession] = None
        self.metrics = PerformanceMetrics()
        self.session_id = f"perf_test_{int(time.time())}"
        self._request_counter = 0
    
    async def __aenter__(self):
        """Async context manager entry."""
        timeout = aiohttp.ClientTimeout(total=60)
        # No connection cap: queueing inside the client would be reported as server latency.
        self.session = aiohttp.ClientSession(timeout=timeout, connector=aiohttp.TCPConnector(limit=0))
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        if self.session:
            await self.session.close()
    
    async def make_request(self, method: str, endpoint: str, **kwargs) -> TestResult:
        """Make a single HTTP request and record metrics."""
        if not self.session:
            raise RuntimeError("Session not initialized")

        self._request_counter += 1
        url = f"{self.base_url}{endpoint}"
        headers = kwargs.pop('headers', {}).copy()

        # Add API key if configured
        if self.api_key:
            headers['X-API-Key'] = self.api_key

        # Add session ID for endpoints that require it
        if 'X-Session-ID' not in headers:
            headers['X-Session-ID'] = f"{self.session_id}_{self._request_counter}"

        kwargs['headers'] = headers
        start_time = time.time()

        try:
            async with self.session.request(method, url, **kwargs) as response:
                body = await response.read()
                response_time = time.time() - start_time
                check = chat_response_error if endpoint.startswith('/v1/chat') else response_error
                error_message = check(response.status, body)

                # Check for rate limiting
                is_rate_limited = response.status == 429
                rate_limit = self._safe_int(response.headers.get('X-RateLimit-Limit'))
                rate_remaining = self._safe_int(response.headers.get('X-RateLimit-Remaining'))

                result = TestResult(
                    endpoint=endpoint,
                    method=method,
                    status_code=response.status,
                    response_time=response_time,
                    timestamp=start_time,
                    success=error_message is None,
                    error_message=error_message,
                    rate_limited=is_rate_limited,
                    rate_limit=rate_limit,
                    rate_remaining=rate_remaining
                )

                self.metrics.add_result(result)
                return result

        except Exception as e:
            response_time = time.time() - start_time
            result = TestResult(
                endpoint=endpoint,
                method=method,
                status_code=0,
                response_time=response_time,
                timestamp=start_time,
                success=False,
                error_message=describe_exception(e)
            )
            self.metrics.add_result(result)
            return result

    def _safe_int(self, value: Optional[str]) -> Optional[int]:
        """Safely convert string to int."""
        if value is None:
            return None
        try:
            return int(value)
        except (ValueError, TypeError):
            return None
    
    def _health_requests(self) -> list[tuple]:
        """Health requests as (method, endpoint, kwargs). All but /health need an admin token."""
        health = [('GET', '/health', {})]
        if self.admin_token:
            admin = {'headers': {'Authorization': f'Bearer {self.admin_token}'}}
            health += [('GET', path, admin) for path in ('/health/ready', '/health/adapters', '/health/system')]
        return health

    async def _run_at_rate(self, duration: float, rps_at: Callable[[float], float],
                           send: Callable[[int], Awaitable[TestResult]]):
        """Start requests on a fixed schedule, without waiting for earlier ones to finish.

        If the server slows down, requests pile up as they would with real
        traffic, instead of the load quietly dropping below the target rate.
        """
        tasks = []
        start = time.monotonic()
        next_at = 0.0
        while next_at < duration:
            delay = start + next_at - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            tasks.append(asyncio.create_task(send(len(tasks))))
            next_at += 1 / max(rps_at(next_at), 1)

        self.metrics.offered_rps = len(tasks) / max(duration, time.monotonic() - start)
        await asyncio.gather(*tasks)

    async def health_check_load(self, duration: int, requests_per_second: int):
        """Generate health check load."""
        print(f"Generating health check load: {requests_per_second} req/s for {duration}s")
        await self._run_at_rate(duration, lambda _: requests_per_second,
                                lambda _: self.make_request('GET', '/health'))

    async def chat_load(self, duration: int, requests_per_second: int):
        """Generate chat endpoint load."""
        if not self.api_key:
            print("Warning: No API key provided, skipping chat load test")
            return

        print(f"Generating chat load: {requests_per_second} req/s for {duration}s")

        def send(i: int):
            return self.make_request('POST', '/v1/chat', json={
                "messages": [{"role": "user", "content": f"Performance test message {i}: Hello, this is a test."}],
                "stream": False
            })

        await self._run_at_rate(duration, lambda _: requests_per_second, send)

    async def mixed_load(self, duration: int, requests_per_second: int):
        """Generate mixed load across different endpoints."""
        print(f"Generating mixed load: {requests_per_second} req/s for {duration}s")

        # /health and /admin endpoints are excluded from the server's application
        # throughput tracking (they are infrastructure endpoints, not user traffic).
        # Include a /v1/ endpoint so the dashboard Throughput metric is populated.
        endpoints = self._health_requests()
        if self.api_key:
            chat_payload = {
                "messages": [{"role": "user", "content": "Performance test"}],
                "stream": False,
            }
            endpoints.append(('POST', '/v1/chat/completions', {'json': chat_payload}))

        def send(i: int):
            method, endpoint, kwargs = endpoints[i % len(endpoints)]
            return self.make_request(method, endpoint, **kwargs)

        await self._run_at_rate(duration, lambda _: requests_per_second, send)

    async def burst_load(self, burst_size: int, burst_count: int, delay: float):
        """Generate burst load pattern."""
        print(f"Generating burst load: {burst_size} requests per burst, {burst_count} bursts")
        
        endpoints = self._health_requests()
        for burst in range(burst_count):
            print(f"Burst {burst + 1}/{burst_count}")
            
            # Create burst of requests
            tasks = []
            for i in range(burst_size):
                method, endpoint, kwargs = endpoints[i % len(endpoints)]
                task = self.make_request(method, endpoint, **kwargs)
                tasks.append(task)
            
            # Execute burst
            await asyncio.gather(*tasks, return_exceptions=True)
            
            # Wait between bursts
            if burst < burst_count - 1:
                await asyncio.sleep(delay)
    
    async def ramp_load(self, start_rps: int, end_rps: int, duration: int):
        """Generate gradually increasing load."""
        print(f"Generating ramp load: {start_rps} to {end_rps} req/s over {duration}s")
        
        endpoints = self._health_requests()

        def send(i: int):
            method, endpoint, kwargs = endpoints[i % len(endpoints)]
            return self.make_request(method, endpoint, **kwargs)

        await self._run_at_rate(duration, lambda t: start_rps + (end_rps - start_rps) * t / duration, send)


async def main():
    """Main function to run performance tests."""
    parser = argparse.ArgumentParser(description='Advanced Performance Test for Orbit Inference Server')
    parser.add_argument('--host', default='http://localhost:3000', help='Server host URL')
    parser.add_argument('--api-key', help='API key for authenticated endpoints')
    parser.add_argument('--admin-token', default=os.environ.get('ORBIT_PERF_ADMIN_TOKEN'),
                       help='Admin bearer token, to include admin-only health endpoints '
                            '(default: $ORBIT_PERF_ADMIN_TOKEN)')
    parser.add_argument('--scenario', choices=['health', 'chat', 'mixed', 'burst', 'ramp'], default='mixed',
                       help='Load test scenario')
    parser.add_argument('--duration', type=int, default=60, help='Test duration in seconds')
    parser.add_argument('--rps', type=int, default=10, help='Requests per second')
    parser.add_argument('--burst-size', type=int, default=50, help='Burst size for burst scenario')
    parser.add_argument('--burst-count', type=int, default=5, help='Number of bursts for burst scenario')
    parser.add_argument('--start-rps', type=int, default=1, help='Starting RPS for ramp scenario')
    parser.add_argument('--end-rps', type=int, default=50, help='Ending RPS for ramp scenario')
    parser.add_argument('--output', default='performance_results', help='Output directory')
    
    args = parser.parse_args()
    
    # Create output directory
    output_dir = Path(args.output)
    output_dir.mkdir(exist_ok=True)
    
    # Generate timestamp for this test run
    timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    
    print("🚀 Starting advanced performance test")
    print(f"Target: {args.host}")
    print(f"Scenario: {args.scenario}")
    print(f"Duration: {args.duration}s")
    print(f"Target RPS: {args.rps}")
    
    async with LoadGenerator(args.host, args.api_key, args.admin_token) as loader:
        start_time = time.time()
        
        # Run selected scenario
        if args.scenario == 'health':
            await loader.health_check_load(args.duration, args.rps)
        elif args.scenario == 'chat':
            await loader.chat_load(args.duration, args.rps)
        elif args.scenario == 'mixed':
            await loader.mixed_load(args.duration, args.rps)
        elif args.scenario == 'burst':
            await loader.burst_load(args.burst_size, args.burst_count, 2.0)
        elif args.scenario == 'ramp':
            await loader.ramp_load(args.start_rps, args.end_rps, args.duration)
        
        end_time = time.time()
        loader.metrics.finish()
        
        # Generate and display results
        summary = loader.metrics.get_summary()
        
        print("\n📊 Performance Test Results")
        print("=" * 50)
        print(f"Total Requests: {summary.get('total_requests', 0)}")
        print(f"Successful: {summary.get('successful_requests', 0)}")
        print(f"Rate Limited (429): {summary.get('rate_limited_requests', 0)}")
        print(f"Failed (other): {summary.get('failed_requests', 0)}")
        print(f"Success Rate: {summary.get('success_rate', 0):.2f}%")
        print(f"Rate Limit Rate: {summary.get('rate_limit_rate', 0):.2f}%")
        if loader.metrics.offered_rps is not None:
            print(f"Offered Load: {loader.metrics.offered_rps:.2f} req/s sent")
        print(f"Requests/Second: {summary.get('requests_per_second', 0):.2f}")
        print(f"Test Duration: {summary.get('test_duration', 0):.2f}s")
        
        if 'response_time_stats' in summary and summary['response_time_stats']:
            stats = summary['response_time_stats']
            print("\nResponse Time Statistics:")
            print(f"  Min: {stats['min']:.3f}s")
            print(f"  Max: {stats['max']:.3f}s")
            print(f"  Mean: {stats['mean']:.3f}s")
            print(f"  Median: {stats['median']:.3f}s")
            print(f"  95th Percentile: {stats['p95']:.3f}s")
            print(f"  99th Percentile: {stats['p99']:.3f}s")
        
        print_warnings(summary, loader.metrics.results)

        # Export results
        csv_file = output_dir / f"performance_test_{args.scenario}_{timestamp}.csv"
        html_file = output_dir / f"performance_test_{args.scenario}_{timestamp}.html"
        
        loader.metrics.export_csv(str(csv_file))
        
        # Generate HTML report
        html_content = generate_html_report(summary, args, timestamp)
        with open(html_file, 'w') as f:
            f.write(html_content)
        
        print("\n📁 Results exported to:")
        print(f"  CSV: {csv_file}")
        print(f"  HTML: {html_file}")
        
        print(f"\n🏁 Performance test completed in {end_time - start_time:.2f}s")


def generate_html_report(summary: dict[str, Any], args: argparse.Namespace, timestamp: str) -> str:
    """Generate an HTML report for the performance test."""
    
    html = f"""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Orbit Inference Server Performance Test Report</title>
    <style>
        body {{ font-family: Arial, sans-serif; margin: 40px; background-color: #f5f5f5; }}
        .container {{ max-width: 1200px; margin: 0 auto; background: white; padding: 30px; border-radius: 10px; box-shadow: 0 2px 10px rgba(0,0,0,0.1); }}
        h1 {{ color: #333; border-bottom: 3px solid #007bff; padding-bottom: 10px; }}
        .metric {{ background: #f8f9fa; padding: 15px; margin: 10px 0; border-radius: 5px; border-left: 4px solid #007bff; }}
        .metric h3 {{ margin-top: 0; color: #007bff; }}
        .stats-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 15px; margin: 20px 0; }}
        .stat-card {{ background: white; padding: 20px; border-radius: 8px; box-shadow: 0 2px 5px rgba(0,0,0,0.1); text-align: center; }}
        .stat-value {{ font-size: 2em; font-weight: bold; color: #007bff; }}
        .stat-label {{ color: #666; margin-top: 5px; }}
        .success {{ color: #28a745; }}
        .warning {{ color: #ffc107; }}
        .danger {{ color: #dc3545; }}
    </style>
</head>
<body>
    <div class="container">
        <h1>🚀 Orbit Inference Server Performance Test Report</h1>
        
        <div class="metric">
            <h3>Test Configuration</h3>
            <p><strong>Target Host:</strong> {args.host}</p>
            <p><strong>Test Scenario:</strong> {args.scenario}</p>
            <p><strong>Duration:</strong> {args.duration} seconds</p>
            <p><strong>Target RPS:</strong> {args.rps}</p>
            <p><strong>Timestamp:</strong> {timestamp}</p>
        </div>
        
        <div class="metric">
            <h3>Overall Results</h3>
            <div class="stats-grid">
                <div class="stat-card">
                    <div class="stat-value">{summary.get('total_requests', 0)}</div>
                    <div class="stat-label">Total Requests</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value success">{summary.get('successful_requests', 0)}</div>
                    <div class="stat-label">Successful</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value warning">{summary.get('rate_limited_requests', 0)}</div>
                    <div class="stat-label">Rate Limited (429)</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value danger">{summary.get('failed_requests', 0)}</div>
                    <div class="stat-label">Failed (other)</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value {'success' if summary.get('success_rate', 0) >= 95 else 'warning' if summary.get('success_rate', 0) >= 80 else 'danger'}">{summary.get('success_rate', 0):.1f}%</div>
                    <div class="stat-label">Success Rate</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value warning">{summary.get('rate_limit_rate', 0):.1f}%</div>
                    <div class="stat-label">Rate Limit Rate</div>
                </div>
            </div>
        </div>
        
        <div class="metric">
            <h3>Performance Metrics</h3>
            <div class="stats-grid">
                <div class="stat-card">
                    <div class="stat-value">{summary.get('requests_per_second', 0):.2f}</div>
                    <div class="stat-label">Requests/Second</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value">{summary.get('test_duration', 0):.2f}s</div>
                    <div class="stat-label">Test Duration</div>
                </div>
            </div>
        </div>
    """
    
    if 'response_time_stats' in summary and summary['response_time_stats']:
        stats = summary['response_time_stats']
        html += f"""
        <div class="metric">
            <h3>Response Time Statistics</h3>
            <div class="stats-grid">
                <div class="stat-card">
                    <div class="stat-value">{stats['min']:.3f}s</div>
                    <div class="stat-label">Minimum</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value">{stats['mean']:.3f}s</div>
                    <div class="stat-label">Mean</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value">{stats['median']:.3f}s</div>
                    <div class="stat-label">Median</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value">{stats['p95']:.3f}s</div>
                    <div class="stat-label">95th Percentile</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value">{stats['p99']:.3f}s</div>
                    <div class="stat-label">99th Percentile</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value">{stats['max']:.3f}s</div>
                    <div class="stat-label">Maximum</div>
                </div>
            </div>
        </div>
        """
    
    html += """
    </div>
</body>
</html>
    """
    
    return html


if __name__ == "__main__":
    asyncio.run(main())
