"""Notification channels.

Two kinds of events flow through the system:

  * "sighting"  — a single new observation. Low-key; shown on the page as an
                  activity feed so you can see raw data arriving. NOT an alert.
  * "cluster"   — a spatial cluster that crossed the threshold. This is the
                  real ALERT: it goes to the page loudly and (optionally) email.

The web page (SSE) receives both and styles them differently. Email only
fires on cluster alerts. Console prints both but labels them.
"""
from __future__ import annotations

import asyncio
import json
import smtplib
from email.message import EmailMessage
from typing import List, Protocol

from .config import EmailConfig
from .models import ClusterAlert, Threat


class Notifier(Protocol):
    async def notify_sighting(self, threat: Threat) -> None: ...
    async def notify_cluster(self, alert: ClusterAlert) -> None: ...


class ConsoleNotifier:
    """Prints events to stdout. Useful for debugging / proof it works."""

    async def notify_sighting(self, threat: Threat) -> None:
        print(f"[sighting] {threat.summary_line()}", flush=True)

    async def notify_cluster(self, alert: ClusterAlert) -> None:
        print(f"[ALERT] {alert.summary_line()}", flush=True)


class SSEBroadcaster:
    """Fans out events to every connected web client via asyncio queues.

    Each connected browser gets its own queue. The poller calls the notify_*
    methods; the web endpoint drains one queue per client. Every queued item
    is a pre-rendered SSE event string (``event: <kind>\\ndata: <json>\\n\\n``).
    """

    def __init__(self) -> None:
        self._subscribers: List[asyncio.Queue] = []
        self._lock = asyncio.Lock()

    async def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        async with self._lock:
            self._subscribers.append(q)
        return q

    async def unsubscribe(self, q: asyncio.Queue) -> None:
        async with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    async def _broadcast(self, event: str, payload: dict) -> None:
        msg = f"event: {event}\ndata: {json.dumps(payload)}\n\n"
        async with self._lock:
            subscribers = list(self._subscribers)
        for q in subscribers:
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass

    async def notify_sighting(self, threat: Threat) -> None:
        await self._broadcast("sighting", threat.to_dict())

    async def notify_cluster(self, alert: ClusterAlert) -> None:
        await self._broadcast("cluster", alert.to_dict())

    @property
    def client_count(self) -> int:
        return len(self._subscribers)


class EmailNotifier:
    """Sends CLUSTER alerts over SMTP. Off unless config.email.enabled.

    Individual sightings are intentionally NOT emailed (too noisy); only
    threshold-crossing clusters are. SMTP is blocking, so we run it in a
    thread to avoid stalling the event loop.
    """

    def __init__(self, cfg: EmailConfig) -> None:
        self.cfg = cfg

    async def notify_sighting(self, threat: Threat) -> None:
        return  # deliberately silent for single sightings

    async def notify_cluster(self, alert: ClusterAlert) -> None:
        if not self.cfg.enabled or not self.cfg.recipients:
            return
        await asyncio.to_thread(self._send_sync, alert)

    def _send_sync(self, alert: ClusterAlert) -> None:
        msg = EmailMessage()
        msg["Subject"] = (
            f"[Invasive species CLUSTER] {alert.count}x {alert.observed_species}"
        )
        msg["From"] = self.cfg.from_address or self.cfg.username
        msg["To"] = ", ".join(self.cfg.recipients)
        body_lines = [
            "A cluster of invasive-species sightings crossed the alert threshold:",
            "",
            alert.summary_line(),
            "",
            "Observations in this cluster:",
        ]
        body_lines += [f"  - {u}" for u in alert.observation_urls]
        msg.set_content("\n".join(body_lines) + "\n")
        with smtplib.SMTP(self.cfg.smtp_host, self.cfg.smtp_port, timeout=30) as s:
            if self.cfg.use_tls:
                s.starttls()
            if self.cfg.username:
                s.login(self.cfg.username, self.cfg.password)
            s.send_message(msg)
