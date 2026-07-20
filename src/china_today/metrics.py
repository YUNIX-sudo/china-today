"""Prometheus metrics. Without per-stage counts and L2 latency, calibrating
filters and picking a model size is blind guesswork.
"""

from __future__ import annotations

from prometheus_client import Counter, Histogram, start_http_server

posts_ingested = Counter(
    "ct_posts_ingested_total", "Posts accepted by a collector", ["source"]
)
posts_dropped = Counter(
    "ct_posts_dropped_total", "Posts dropped", ["stage", "reason"]
)
l1_decisions = Counter(
    "ct_l1_decisions_total", "L1 filter decisions", ["result"]
)
l2_decisions = Counter(
    "ct_l2_decisions_total", "L2 filter decisions", ["result"]
)
posts_published = Counter("ct_posts_published_total", "Posts sent to editor")

l2_latency = Histogram(
    "ct_l2_latency_seconds", "L2 LLM analysis latency",
    buckets=(0.5, 1, 2, 5, 10, 20, 40, 80),
)


def serve(port: int = 9000) -> None:
    start_http_server(port)
