"""
Metrics Service for Prometheus Integration

Provides centralized metrics collection and monitoring for the ORBIT server.
"""

import time
import os
import psutil
import asyncio
from typing import Any, Optional
from datetime import datetime
from collections import deque
from prometheus_client import (
    Counter,
    Histogram,
    Gauge,
    generate_latest,
    CollectorRegistry,
)
try:
    # Optional default collectors for richer metrics
    from prometheus_client import ProcessCollector, PlatformCollector, GCCollector
except (ImportError, AttributeError):  # pragma: no cover - optional depending on prometheus_client version
    ProcessCollector = PlatformCollector = GCCollector = None
try:
    from prometheus_client import multiprocess
except (ImportError, AttributeError):  # pragma: no cover
    multiprocess = None
import logging

logger = logging.getLogger(__name__)

_instance: "MetricsService | None" = None


def set_metrics_service_instance(instance: "MetricsService | None") -> None:
    """Expose the app's MetricsService as a module-level singleton so retrievers
    (which have no access to FastAPI's app.state) can record intent-template
    metrics without threading the instance through the service-injection chain."""
    global _instance
    _instance = instance


def get_metrics_service_instance() -> "MetricsService | None":
    """Return the singleton set by set_metrics_service_instance, or None if
    metrics haven't been initialized (or are disabled) yet."""
    return _instance


class MetricsService:
    """Service for collecting and exposing Prometheus metrics"""
    
    def __init__(self, config: dict[str, Any]):
        self.config = config
        
        # Get monitoring configuration with defaults
        monitoring_config = config.get('monitoring', {})
        self.enabled = monitoring_config.get('enabled', True)
        
        metrics_config = monitoring_config.get('metrics', {})
        self.collection_interval = metrics_config.get('collection_interval', 5)
        self.time_series_window = metrics_config.get('time_window', 300)  # 5 minutes default
        self.prometheus_enabled = metrics_config.get('prometheus', {}).get('enabled', True)
        
        self.websocket_update_interval = metrics_config.get('websocket_update_interval', 5)
        
        # Alert thresholds (for future use)
        alerts_config = monitoring_config.get('alerts', {})
        self.cpu_threshold = alerts_config.get('cpu_threshold', 90)
        self.memory_threshold = alerts_config.get('memory_threshold', 85)
        self.error_rate_threshold = alerts_config.get('error_rate_threshold', 5)
        self.response_time_threshold = alerts_config.get('response_time_threshold', 5000)
        
        # Only initialize if monitoring is enabled
        if not self.enabled:
            logger.info("Metrics collection disabled by configuration")
            return
        
        # Get current process for process-specific metrics
        self.process = psutil.Process(os.getpid())
        self.process.cpu_percent(interval=None)  # Initialize CPU measurement
            
        # Prepare registry with optional multiprocess support
        self.registry = CollectorRegistry()
        try:
            if multiprocess and os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
                multiprocess.MultiProcessCollector(self.registry)
            else:
                # Register default process/platform collectors when not using multiprocess
                if ProcessCollector:
                    ProcessCollector(registry=self.registry)
                if PlatformCollector:
                    PlatformCollector(registry=self.registry)
                if GCCollector:
                    GCCollector(registry=self.registry)
        except Exception as e:  # noqa: BLE001 - prometheus_client collector registration is version-dependent and optional
            logger.debug(f"Prometheus default collectors setup skipped: {e}")
        
        # Request metrics
        self.request_counter = Counter(
            'orbit_http_requests_total',
            'Total number of HTTP requests',
            ['method', 'endpoint', 'status'],
            registry=self.registry
        )
        
        # Customize buckets if configured
        buckets = metrics_config.get('request_duration_buckets_seconds', None)
        self.request_duration = Histogram(
            'orbit_http_request_duration_seconds',
            'HTTP request latency',
            ['method', 'endpoint'],
            registry=self.registry,
            buckets=buckets if buckets else Histogram.DEFAULT_BUCKETS,
        )

        # In-flight requests
        self.http_inprogress = Gauge(
            'orbit_http_requests_in_progress',
            'In-progress HTTP requests',
            ['method', 'endpoint'],
            registry=self.registry,
        )
        
        # Adapter metrics
        self.adapter_requests = Counter(
            'orbit_adapter_requests_total',
            'Total adapter requests',
            ['adapter', 'status'],
            registry=self.registry
        )
        
        self.adapter_latency = Histogram(
            'orbit_adapter_latency_seconds',
            'Adapter response latency',
            ['adapter'],
            registry=self.registry
        )
        
        self.adapter_circuit_state = Gauge(
            'orbit_adapter_circuit_breaker_state',
            'Circuit breaker state (0=closed, 1=open, 2=half-open)',
            ['adapter'],
            registry=self.registry
        )
        
        # System metrics
        self.cpu_usage = Gauge(
            'orbit_cpu_usage_percent',
            'CPU usage percentage',
            registry=self.registry
        )
        
        self.memory_usage = Gauge(
            'orbit_memory_usage_mb',
            'Memory usage in MB',
            registry=self.registry,
        )
        
        self.thread_pool_active = Gauge(
            'orbit_thread_pool_active_threads',
            'Active threads in thread pool',
            ['pool'],
            registry=self.registry
        )
        
        self.thread_pool_queued = Gauge(
            'orbit_thread_pool_queued_tasks',
            'Queued tasks in thread pool',
            ['pool'],
            registry=self.registry
        )
        
        # WebSocket connections
        self.websocket_connections = Gauge(
            'orbit_websocket_connections',
            'Active WebSocket connections',
            registry=self.registry
        )
        
        # Authentication metrics
        self.auth_attempts = Counter(
            'orbit_auth_attempts_total',
            'Authentication attempts',
            ['result'],
            registry=self.registry
        )
        
        self.active_sessions = Gauge(
            'orbit_active_sessions',
            'Active user sessions',
            registry=self.registry
        )
        
        # API Key metrics
        self.api_key_usage = Counter(
            'orbit_api_key_usage_total',
            'API key usage',
            ['key_id'],
            registry=self.registry
        )
        
        # Health check metrics
        self.health_check_status = Gauge(
            'orbit_health_check_status',
            'Health check status (1=healthy, 0=unhealthy)',
            ['component'],
            registry=self.registry
        )

        # Intent template retrieval metrics
        self.intent_template_matches = Counter(
            'orbit_intent_template_matches_total',
            'Intent template match outcomes',
            ['adapter', 'template_id', 'outcome'],
            registry=self.registry
        )

        self.intent_confidence = Histogram(
            'orbit_intent_confidence',
            'Top-candidate confidence score for intent template matches',
            ['adapter'],
            buckets=(0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0),
            registry=self.registry
        )

        self.intent_rows_returned = Histogram(
            'orbit_intent_rows_returned',
            'Rows returned by an executed intent template',
            ['adapter', 'template_id'],
            registry=self.registry
        )

        self.intent_row_cap_applied = Counter(
            'orbit_intent_row_cap_applied_total',
            'Times the query guard clamped or injected a row cap',
            ['adapter'],
            registry=self.registry
        )

        self.intent_guard_rejections = Counter(
            'orbit_intent_guard_rejections_total',
            'Times the query guard rejected a rendered query',
            ['adapter', 'reason'],
            registry=self.registry
        )

        # Cost alert metrics
        self.cost_budget_evaluations = Counter(
            'orbit_cost_budget_evaluations_total',
            'Background checks of a cost budget (ok/error)',
            ['status'],
            registry=self.registry
        )
        for status in ('ok', 'error'):
            self.cost_budget_evaluations.labels(status=status)

        self.cost_alert_deliveries = Counter(
            'orbit_cost_alert_deliveries_total',
            'Attempts to send a cost alert, by outcome (delivered/retry/dead/lease_lost)',
            ['transport', 'status'],
            registry=self.registry
        )

        # Absent until an alert is given up. Unlike the counter, it shows a failure
        # that happened before the first scrape after a start.
        self.cost_alert_last_dead = Gauge(
            'orbit_cost_alert_last_dead_timestamp_seconds',
            'Unix time at which a cost alert was last given up',
            ['transport'],
            registry=self.registry
        )
        
        # Time series data for dashboard - support up to 1 hour for time window selector
        max_data_points = max(self.time_series_window, 3600) // self.collection_interval
        self.time_series_data = {
            'cpu': deque(maxlen=max_data_points),
            'memory': deque(maxlen=max_data_points),
            'requests_per_second': deque(maxlen=max_data_points),
            'error_rate': deque(maxlen=max_data_points),
            'response_time': deque(maxlen=max_data_points),
            'response_time_p50': deque(maxlen=max_data_points),
            'response_time_p95': deque(maxlen=max_data_points),
            'response_time_p99': deque(maxlen=max_data_points),
            'timestamps': deque(maxlen=max_data_points)
        }
        
        # Request tracking for rate calculations
        self.total_requests = 0
        self.request_timestamps = deque(maxlen=1000)
        self.error_timestamps = deque(maxlen=1000)
        self.response_times = deque(maxlen=100)

        # Per-endpoint tracking for latency breakdown (bounded)
        self.endpoint_stats: dict[str, dict[str, Any]] = {}
        self._max_tracked_endpoints = 200

        # Start background metrics collection
        self._collection_task = None
        self._start_time = time.time()

    def _should_track_application_endpoint(self, endpoint: str) -> bool:
        """Return True only for user-facing ORBIT application routes."""
        if not endpoint:
            return False

        excluded_exact_paths = {
            "__unmatched_route__",
            "/",
            "/favicon.ico",
            "/metrics",
            "/metrics/json",
            "/openapi.json",
            "/docs",
            "/redoc",
        }
        excluded_prefixes = (
            "/static/",
            "/auth",
            "/admin",
            "/health",
            "/metrics/",
            "/.well-known/",
        )

        if endpoint in excluded_exact_paths:
            return False
        if endpoint.startswith(excluded_prefixes):
            return False

        return True
    
    async def start_collection(self):
        """Start background metrics collection"""
        if not self.enabled:
            logger.info("Metrics collection disabled - skipping background task")
            return
            
        if not self._collection_task:
            self._collection_task = asyncio.create_task(self._collect_system_metrics())
            logger.info(f"Started metrics collection task (interval: {self.collection_interval}s)")
    
    async def stop_collection(self):
        """Stop background metrics collection"""
        if self._collection_task:
            self._collection_task.cancel()
            try:
                await self._collection_task
            except asyncio.CancelledError:
                pass
            logger.info("Stopped metrics collection task")
    
    def _calculate_percentile(self, data: list[float], percentile: float) -> float:
        """Calculate percentile from a list of values"""
        if not data:
            return 0.0
        sorted_data = sorted(data)
        index = (percentile / 100.0) * (len(sorted_data) - 1)
        lower = int(index)
        upper = lower + 1
        if upper >= len(sorted_data):
            return sorted_data[-1]
        weight = index - lower
        return sorted_data[lower] * (1 - weight) + sorted_data[upper] * weight

    async def _collect_system_metrics(self):
        """Continuously collect system metrics"""
        while True:
            try:
                # Collect CPU and memory for the current process
                cpu_percent = self.process.cpu_percent(interval=None)
                memory_info = self.process.memory_info()
                memory_mb = round(memory_info.rss / (1024 * 1024), 2)

                # Update gauges
                self.cpu_usage.set(cpu_percent)
                self.memory_usage.set(memory_mb)

                # Calculate request rate using a 10-second window for more accurate current rate
                now = time.time()
                rate_cutoff = now - 10  # 10-second window for current rate
                error_cutoff = now - 60  # 60-second window for error rate
                recent_requests = [t for t in self.request_timestamps if t > rate_cutoff]
                # Calculate actual time span for accurate rate calculation
                if recent_requests:
                    time_span = now - min(recent_requests)
                    # Use actual time span, but ensure at least 1 second to avoid division issues
                    time_span = max(time_span, 1.0)
                    requests_per_second = len(recent_requests) / time_span
                else:
                    requests_per_second = 0.0

                # Calculate error rate using 60-second window
                recent_errors = [t for t in self.error_timestamps if t > error_cutoff]
                error_rate_requests = [t for t in self.request_timestamps if t > error_cutoff]
                error_rate = (len(recent_errors) / len(error_rate_requests) * 100) if error_rate_requests else 0

                # Calculate response time statistics
                response_times_list = list(self.response_times)
                avg_response_time = sum(response_times_list) / len(response_times_list) if response_times_list else 0
                p50_response_time = self._calculate_percentile(response_times_list, 50)
                p95_response_time = self._calculate_percentile(response_times_list, 95)
                p99_response_time = self._calculate_percentile(response_times_list, 99)

                # Store time series data
                timestamp = datetime.now().isoformat()
                self.time_series_data['cpu'].append(cpu_percent)

                # Calculate memory percentage relative to total system memory
                total_mem = psutil.virtual_memory().total
                memory_percent = (memory_info.rss / total_mem) * 100 if total_mem > 0 else 0
                self.time_series_data['memory'].append(memory_percent)

                self.time_series_data['requests_per_second'].append(requests_per_second)
                self.time_series_data['error_rate'].append(error_rate)
                self.time_series_data['response_time'].append(avg_response_time * 1000)  # Convert to ms
                self.time_series_data['response_time_p50'].append(p50_response_time * 1000)
                self.time_series_data['response_time_p95'].append(p95_response_time * 1000)
                self.time_series_data['response_time_p99'].append(p99_response_time * 1000)
                self.time_series_data['timestamps'].append(timestamp)

                await asyncio.sleep(self.collection_interval)

            except Exception as e:  # noqa: BLE001 - background collection loop must not crash on a transient failure
                logger.error(f"Error collecting system metrics: {e}")
                await asyncio.sleep(self.collection_interval)
    
    def record_request(self, method: str, endpoint: str, status: int, duration: float):
        """Record HTTP request metrics"""
        if not self.enabled:
            return
        if not self._should_track_application_endpoint(endpoint):
            return
            
        self.request_counter.labels(method=method, endpoint=endpoint, status=str(status)).inc()
        self.request_duration.labels(method=method, endpoint=endpoint).observe(duration)
        self.total_requests += 1
        
        # Track for rate calculations
        now = time.time()
        self.request_timestamps.append(now)
        if status >= 400:
            self.error_timestamps.append(now)
        self.response_times.append(duration)

        # Track per-endpoint stats
        if endpoint not in self.endpoint_stats:
            if len(self.endpoint_stats) >= self._max_tracked_endpoints:
                min_key = min(self.endpoint_stats, key=lambda k: self.endpoint_stats[k]['total'])
                del self.endpoint_stats[min_key]
            self.endpoint_stats[endpoint] = {'total': 0, 'errors': 0, 'total_duration': 0.0, 'method': method}
        ep = self.endpoint_stats[endpoint]
        ep['total'] += 1
        if status >= 400:
            ep['errors'] += 1
        ep['total_duration'] += duration
    
    def record_adapter_request(self, adapter: str, status: str, duration: float):
        """Record adapter request metrics"""
        if not self.enabled:
            return
        self.adapter_requests.labels(adapter=adapter, status=status).inc()
        self.adapter_latency.labels(adapter=adapter).observe(duration)
    
    def record_intent_outcome(self, adapter: str, template_id: Optional[str], outcome: str,
                               confidence: Optional[float] = None):
        """Record an intent template match outcome (executed/below_threshold/
        param_validation_failed/no_match/datasource_unavailable/error)."""
        if not self.enabled:
            return
        self.intent_template_matches.labels(
            adapter=adapter, template_id=template_id or 'none', outcome=outcome
        ).inc()
        if confidence is not None:
            self.intent_confidence.labels(adapter=adapter).observe(confidence)

    def record_intent_rows_returned(self, adapter: str, template_id: str, rows: int):
        """Record rows returned by a successfully executed intent template."""
        if not self.enabled:
            return
        self.intent_rows_returned.labels(adapter=adapter, template_id=template_id).observe(rows)

    def record_intent_row_cap_applied(self, adapter: str):
        """Record that the query guard clamped or injected a row cap."""
        if not self.enabled:
            return
        self.intent_row_cap_applied.labels(adapter=adapter).inc()

    def record_intent_guard_rejection(self, adapter: str, reason: str):
        """Record that the query guard rejected a rendered query."""
        if not self.enabled:
            return
        self.intent_guard_rejections.labels(adapter=adapter, reason=reason).inc()

    def record_cost_budget_evaluation(self, status: str):
        """Record a background check of one cost budget (ok/error)."""
        if not self.enabled:
            return
        self.cost_budget_evaluations.labels(status=status).inc()

    def prepare_cost_alert_deliveries(self, transports: list[str]):
        """Export every outcome as 0 from the start: Prometheus' increase() does not
        see the first event of a series that did not exist before. An event before
        the first scrape is still missed; see cost_alert_last_dead."""
        if not self.enabled:
            return
        for transport in transports:
            for status in ('delivered', 'retry', 'dead', 'lease_lost'):
                self.cost_alert_deliveries.labels(transport=transport, status=status)

    def record_cost_alert_delivery(self, transport: str, status: str):
        """Record the outcome of one attempt to send a cost alert."""
        if not self.enabled:
            return
        self.cost_alert_deliveries.labels(transport=transport, status=status).inc()
        if status == 'dead':
            self.cost_alert_last_dead.labels(transport=transport).set_to_current_time()

    def update_circuit_breaker_state(self, adapter: str, state: str):
        """Update circuit breaker state metric"""
        if not self.enabled:
            return
        state_map = {'closed': 0, 'open': 1, 'half-open': 2}
        self.adapter_circuit_state.labels(adapter=adapter).set(state_map.get(state, -1))
    
    def update_thread_pool_metrics(self, pool_stats: dict[str, Any]):
        """Update thread pool metrics"""
        if not self.enabled:
            return
        for pool_name, stats in pool_stats.items():
            if isinstance(stats.get('active_threads'), int):
                self.thread_pool_active.labels(pool=pool_name).set(stats['active_threads'])
            if isinstance(stats.get('queued_tasks'), int):
                self.thread_pool_queued.labels(pool=pool_name).set(stats['queued_tasks'])
    
    def record_auth_attempt(self, success: bool):
        """Record authentication attempt"""
        if not self.enabled:
            return
        result = 'success' if success else 'failure'
        self.auth_attempts.labels(result=result).inc()
    
    def update_active_sessions(self, count: int):
        """Update active sessions count"""
        if not self.enabled:
            return
        self.active_sessions.set(count)
    
    def record_api_key_usage(self, key_id: str):
        """Record API key usage"""
        if not self.enabled:
            return
        self.api_key_usage.labels(key_id=key_id).inc()
    
    def update_health_status(self, component: str, healthy: bool):
        """Update health check status"""
        if not self.enabled:
            return
        self.health_check_status.labels(component=component).set(1 if healthy else 0)
    
    def is_enabled(self) -> bool:
        """Check if monitoring is enabled"""
        return self.enabled
    
    def is_prometheus_enabled(self) -> bool:
        """Check if Prometheus endpoint is enabled"""
        return self.enabled and self.prometheus_enabled
    
    def get_prometheus_metrics(self) -> bytes:
        """Get Prometheus metrics in text format"""
        if not self.is_prometheus_enabled():
            return b"# Prometheus metrics disabled\n"
        return generate_latest(self.registry)
    
    def get_dashboard_metrics(self) -> dict[str, Any]:
        """Get metrics formatted for dashboard display"""
        uptime_seconds = time.time() - self._start_time
        uptime_str = self._format_uptime(uptime_seconds)

        # Calculate current rates using a 10-second window for more accurate current rate
        now = time.time()
        # Use 10 seconds for current rate, 60 seconds for error rate calculation
        rate_cutoff = now - 10  # 10-second window for current rate
        error_cutoff = now - 60  # 60-second window for error rate
        recent_requests = [t for t in self.request_timestamps if t > rate_cutoff]
        # Calculate actual time span for accurate rate calculation
        if recent_requests:
            time_span = now - min(recent_requests)
            # Use actual time span, but ensure at least 1 second to avoid division issues
            time_span = max(time_span, 1.0)
            requests_per_second = len(recent_requests) / time_span
        else:
            requests_per_second = 0.0
        recent_errors = [t for t in self.error_timestamps if t > error_cutoff]
        error_rate_requests = [t for t in self.request_timestamps if t > error_cutoff]
        error_rate = (len(recent_errors) / len(error_rate_requests) * 100) if error_rate_requests else 0

        # Process-specific metrics
        process_cpu_percent = self.process.cpu_percent(interval=None)
        process_memory_info = self.process.memory_info()
        process_memory_gb = round(process_memory_info.rss / (1024 * 1024 * 1024), 2)

        total_memory = psutil.virtual_memory()
        process_memory_percent = round((process_memory_info.rss / total_memory.total) * 100, 1) if total_memory.total > 0 else 0

        # Calculate current percentiles
        response_times_list = list(self.response_times)
        avg_response_time = sum(response_times_list) / len(response_times_list) * 1000 if response_times_list else 0
        p50_response_time = self._calculate_percentile(response_times_list, 50) * 1000
        p95_response_time = self._calculate_percentile(response_times_list, 95) * 1000
        p99_response_time = self._calculate_percentile(response_times_list, 99) * 1000

        # Top 10 endpoints by request count
        sorted_endpoints = sorted(
            self.endpoint_stats.items(),
            key=lambda x: x[1]['total'],
            reverse=True
        )[:10]
        endpoint_list = []
        for ep_path, stats in sorted_endpoints:
            avg_ms = (stats['total_duration'] / stats['total'] * 1000) if stats['total'] > 0 else 0
            error_pct = (stats['errors'] / stats['total'] * 100) if stats['total'] > 0 else 0
            endpoint_list.append({
                'endpoint': ep_path,
                'method': stats.get('method', 'GET'),
                'total_requests': stats['total'],
                'avg_latency_ms': round(avg_ms, 1),
                'error_rate': round(error_pct, 2)
            })

        return {
            'system': {
                'cpu_percent': round(process_cpu_percent, 1),
                'memory_gb': process_memory_gb,
                'memory_percent': process_memory_percent,
                'disk_usage_percent': round(psutil.disk_usage('/').percent, 1),
                'uptime': uptime_str,
                'uptime_seconds': uptime_seconds
            },
            'requests': {
                'total': self.total_requests,
                'per_second': round(requests_per_second, 2),
                'error_rate': round(error_rate, 2),
                'avg_response_time': round(avg_response_time, 2),
                'p50_response_time': round(p50_response_time, 2),
                'p95_response_time': round(p95_response_time, 2),
                'p99_response_time': round(p99_response_time, 2)
            },
            'time_series': {
                'cpu': list(self.time_series_data['cpu']),
                'memory': list(self.time_series_data['memory']),
                'requests_per_second': list(self.time_series_data['requests_per_second']),
                'error_rate': list(self.time_series_data['error_rate']),
                'response_time': list(self.time_series_data['response_time']),
                'response_time_p50': list(self.time_series_data['response_time_p50']),
                'response_time_p95': list(self.time_series_data['response_time_p95']),
                'response_time_p99': list(self.time_series_data['response_time_p99']),
                'timestamps': list(self.time_series_data['timestamps'])
            },
            'endpoint_stats': endpoint_list,
            'thresholds': {
                'cpu': self.cpu_threshold,
                'memory': self.memory_threshold,
                'error_rate': self.error_rate_threshold,
                'response_time_ms': self.response_time_threshold,
            }
        }
    
    def _format_uptime(self, seconds: float) -> str:
        """Format uptime in human-readable format"""
        days = int(seconds // 86400)
        hours = int((seconds % 86400) // 3600)
        minutes = int((seconds % 3600) // 60)
        
        parts = []
        if days > 0:
            parts.append(f"{days}d")
        if hours > 0:
            parts.append(f"{hours}h")
        if minutes > 0:
            parts.append(f"{minutes}m")
        
        return " ".join(parts) if parts else "< 1m"
    
    async def close(self):
        """Clean up resources"""
        await self.stop_collection()
