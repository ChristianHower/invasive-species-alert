"""Notification channels.

Alerts are pushed to one or more notifiers. For the MVP the only live
channel is the web page (via the SSE broadcaster). Email is implemented but
gated behind config and off by default; enabling it is a config change, not
a code change.
"""
from __future__ import annotations

import asyncio
import json
import smtplib
from email.message import EmailMessage
from typing import List, Protocol

from .config import EmailConfig
from .models import Threat


class Notifier(Protocol):
    async def notify(self, threat: Threat) -> None: ...


class ConsoleNotifier:
    """Prints alerts to stdout. Useful for debugging / proof it works."""

    async def notify(self, threat: Threat) -> None:
        print(f"[ALERT] {threat.summary_line()}", flush=True)


class SSEBroadcaster:
    """Fans out threats to every connected web client via asyncio queues.

    Each connected browser gets its own queue. The poller calls ``notify``;
    the web endpoint drains one queue per client.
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

    async def notify(self, threat: Threat) -> None:
        payload = json.dumps(threat.to_dict())
        async with self._lock:
            subscribers = list(self._subscribers)
        for q in subscribers:
            # Never let a slow/full client block the poller.
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    @property
    def client_count(self) -> int:
        return len(self._subscribers)


class EmailNotifier:
    """Sends alerts over SMTP. Disabled unless config.email.enabled is true.

    SMTP is blocking, so we run it in a thread to avoid stalling the loop.
    """

    def __init__(self, cfg: EmailConfig) -> None:
        self.cfg = cfg

    async def notify(self, threat: Threat) -> None:
        if not self.cfg.enabled or not self.cfg.recipients:
            return
        await asyncio.to_thread(self._send_sync, threat)

    def _send_sync(self, threat: Threat) -> None:
        msg = EmailMessage()
        msg["Subject"] = f"[Invasive species alert] {threat.observed_species}"
        msg["From"] = self.cfg.from_address or self.cfg.username
        msg["To"] = ", ".join(self.cfg.recipients)
        msg.set_content(
            "A new potential invasive-species sighting was logged:\n\n"
            f"{threat.summary_line()}\n"
        )
        with smtplib.SMTP(self.cfg.smtp_host, self.cfg.smtp_port, timeout=30) as s:
            if self.cfg.use_tls:
                s.starttls()
            if self.cfg.username:
                s.login(self.cfg.username, self.cfg.password)
            s.send_message(msg)
