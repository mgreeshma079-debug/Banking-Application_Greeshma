"""Minimal RabbitMQ publisher (topic exchange `bank.events`, persistent messages)."""
from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timezone

import pika

from .common import correlation_id_var

RABBITMQ_URL = os.getenv("RABBITMQ_URL", "amqp://guest:guest@rabbitmq:5672/")
EXCHANGE = "bank.events"
logger = logging.getLogger("events")


def publish(routing_key: str, payload: dict, correlation_id: str | None = None, event_id: str | None = None) -> None:
    """Publish one event. Raises on failure so callers (e.g. the outbox relay) can retry."""
    body = dict(payload)
    body.setdefault("event_id", event_id or str(uuid.uuid4()))
    body.setdefault("event_type", routing_key)
    body.setdefault("occurred_at", datetime.now(timezone.utc).isoformat())
    cid = correlation_id or correlation_id_var.get()
    body.setdefault("correlation_id", cid)
    params = pika.URLParameters(RABBITMQ_URL)
    params.socket_timeout = 3
    params.blocked_connection_timeout = 3
    connection = pika.BlockingConnection(params)
    try:
        channel = connection.channel()
        channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
        channel.basic_publish(
            exchange=EXCHANGE,
            routing_key=routing_key,
            body=json.dumps(body, default=str),
            properties=pika.BasicProperties(
                content_type="application/json",
                delivery_mode=2,  # persistent
                correlation_id=cid,
                message_id=body["event_id"],
            ),
        )
    finally:
        connection.close()


def publish_best_effort(routing_key: str, payload: dict) -> None:
    """Fire-and-forget publish for non-critical events (e.g. login)."""
    try:
        publish(routing_key, payload)
    except Exception as exc:
        logger.warning("event publish failed for %s: %s", routing_key, exc.__class__.__name__)
