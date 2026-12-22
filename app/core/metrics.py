"""Minimal Prometheus-compatible process metrics with no external dependency."""

from __future__ import annotations

import threading
import time


class Metrics:
    def __init__(self) -> None:
        self.started = time.monotonic()
        self.requests = 0
        self.requests_by_status: dict[int, int] = {}
        self.request_duration_seconds = 0.0
        self.lock = threading.Lock()

    def observe(self, status_code: int, duration: float) -> None:
        with self.lock:
            self.requests += 1
            self.requests_by_status[status_code] = self.requests_by_status.get(status_code, 0) + 1
            self.request_duration_seconds += duration

    def render(self) -> str:
        with self.lock:
            uptime = time.monotonic() - self.started
            lines = [
                "# HELP app_uptime_seconds Process uptime in seconds.",
                "# TYPE app_uptime_seconds gauge",
                f"app_uptime_seconds {uptime:.3f}",
                "# HELP http_requests_total HTTP requests by status code.",
                "# TYPE http_requests_total counter",
            ]
            for status_code in sorted(self.requests_by_status):
                lines.append(
                    f'http_requests_total{{status="{status_code}"}} '
                    f"{self.requests_by_status[status_code]}"
                )
            lines.extend(
                [
                    "# HELP http_request_duration_seconds_total "
                    "Total request-processing duration.",
                    "# TYPE http_request_duration_seconds_total counter",
                    f"http_request_duration_seconds_total {self.request_duration_seconds:.6f}",
                ]
            )
            return "\n".join(lines) + "\n"


metrics = Metrics()
