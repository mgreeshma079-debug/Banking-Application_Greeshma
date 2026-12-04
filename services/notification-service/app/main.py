"""notification-service: consumes bank events from RabbitMQ and records notifications.

The queue is durable and messages are persistent, so if this service is down events wait
in RabbitMQ and are processed when it comes back. Consumption is idempotent (event_id is
unique), so a redelivered message never creates a duplicate notification.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Optional

import pika
from fastapi import Depends, FastAPI, Query
from sqlalchemy import JSON, DateTime, String, UniqueConstraint, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .common import CurrentUser, correlation_id_var, get_current_user, install_common, log_event, require_admin, setup_logging
from .db import Base, SessionLocal, db_healthy, get_db, init_db

logger = setup_logging()
RABBITMQ_URL = os.getenv("RABBITMQ_URL", "amqp://guest:guest@rabbitmq:5672/")
EXCHANGE = "bank.events"
QUEUE = "notification-service.events"
BINDINGS = ["transfer.completed", "deposit.completed", "withdrawal.completed", "user.login"]
consumer_state = {"connected": False, "consumed": 0, "last_error": None}


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    event_id: Mapped[str] = mapped_column(String(64), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    event_type: Mapped[str] = mapped_column(String(50))
    channel: Mapped[str] = mapped_column(String(10), default="IN_APP")
    message: Mapped[str] = mapped_column(String(300))
    payload: Mapped[dict] = mapped_column(JSON)
    correlation_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="RECORDED")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    # unique per (event, recipient) so a redelivered message is idempotent
    __table_args__ = (UniqueConstraint("event_id", "user_id", name="uq_event_user"),)


def build_notifications(event: dict) -> list[tuple[str, str]]:
    """Return (user_id, message) pairs for an event."""
    et = event.get("event_type")
    amt = f"INR {event.get('amount')}"
    if et == "transfer.completed":
        out = [(event["source_user_id"], f"Transfer of {amt} from {event['source_account']} to {event['destination_account']} completed.")]
        if event.get("destination_user_id"):
            out.append((event["destination_user_id"], f"You received {amt} in {event['destination_account']} from {event['source_account']}."))
        return out
    if et == "deposit.completed":
        return [(event["destination_user_id"], f"Deposit of {amt} credited to {event['destination_account']}.")]
    if et == "withdrawal.completed":
        return [(event["source_user_id"], f"Withdrawal of {amt} debited from {event['source_account']}.")]
    if et == "user.login":
        return [(event["user_id"], "New login to your account.")]
    return []


def handle_event(event: dict) -> int:
    created = 0
    for user_id, message in build_notifications(event):
        with SessionLocal() as db:
            db.add(Notification(event_id=event["event_id"], user_id=user_id, event_type=event["event_type"],
                                message=message, payload=event, correlation_id=event.get("correlation_id")))
            try:
                db.commit()
                created += 1
            except IntegrityError:
                db.rollback()  # duplicate delivery - already recorded
    return created


def on_message(channel, method, properties, body) -> None:
    try:
        event = json.loads(body)
        correlation_id_var.set(event.get("correlation_id") or (properties.correlation_id or "-"))
        n = handle_event(event)
        consumer_state["consumed"] += 1
        log_event(logger, "event consumed", event_type=event.get("event_type"), event_id=event.get("event_id"), notifications=n)
        channel.basic_ack(delivery_tag=method.delivery_tag)
    except Exception as exc:
        logger.exception("failed to process event: %s", exc)
        # requeue once; poison messages are dropped after redelivery to avoid hot loops
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=not method.redelivered)


def consume_forever() -> None:
    while True:
        try:
            conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
            ch = conn.channel()
            ch.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
            ch.queue_declare(queue=QUEUE, durable=True)
            for key in BINDINGS:
                ch.queue_bind(queue=QUEUE, exchange=EXCHANGE, routing_key=key)
            ch.basic_qos(prefetch_count=10)
            ch.basic_consume(queue=QUEUE, on_message_callback=on_message)
            consumer_state.update(connected=True, last_error=None)
            logger.info("consumer connected; waiting for events")
            ch.start_consuming()
        except Exception as exc:
            consumer_state.update(connected=False, last_error=exc.__class__.__name__)
            logger.warning("consumer disconnected (%s); reconnecting in 3s", exc.__class__.__name__)
            time.sleep(3)


def to_dict(n: Notification) -> dict:
    return {"id": n.id, "event_type": n.event_type, "message": n.message, "channel": n.channel, "status": n.status,
            "event_id": n.event_id, "correlation_id": n.correlation_id, "created_at": n.created_at}


app = FastAPI(title="notification-service", version="1.0.0")
install_common(app, logger)


@app.on_event("startup")
def startup() -> None:
    init_db(logger)
    threading.Thread(target=consume_forever, daemon=True, name="event-consumer").start()


@app.get("/health")
def health():
    ok = db_healthy()
    return {"service": "notification-service", "status": "UP" if ok else "DEGRADED",
            "checks": {"database": "UP" if ok else "DOWN", "broker_consumer": "UP" if consumer_state["connected"] else "DOWN"},
            "events_consumed": consumer_state["consumed"]}


@app.get("/notifications")
def my_notifications(event_type: Optional[str] = None, limit: int = Query(default=50, le=200),
                     user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    q = select(Notification).where(Notification.user_id == user.user_id)
    if event_type:
        q = q.where(Notification.event_type == event_type)
    return [to_dict(n) for n in db.scalars(q.order_by(Notification.created_at.desc()).limit(limit))]


@app.get("/notifications/all")
def all_notifications(limit: int = Query(default=100, le=500), _: CurrentUser = Depends(require_admin),
                      db: Session = Depends(get_db)):
    return [{**to_dict(n), "user_id": n.user_id} for n in
            db.scalars(select(Notification).order_by(Notification.created_at.desc()).limit(limit))]
