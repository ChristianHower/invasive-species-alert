"""Notification channels.

Two kinds of events flow through the system:

  * "sighting"  — a single new observation. Low-key; shown on the page as an
                  activity feed so you can see raw data arriving. NOT an alert.
  * "alert"     — a species assessment that crossed the alert rules. This is
                  the real ALERT: it goes to the page loudly and (optionally)
                  email.
  * "assessments" — the full ranked species list, broadcast each cycle.

The web page (SSE) receives all three. Email only fires on alerts.
"""
from __future__ import annotations

import asyncio
import json
import smtplib
from email.message import EmailMessage
from typing import List, Protocol

from .config import EmailConfig
from .models import SpeciesAssessment, Threat


class Notifier(Protocol):
    async def notify_sighting(self, threat: Threat) -> None: ...
    async def notify_alert(self, a: SpeciesAssessment) -> None: ...
    async def notify_assessments(self, assessments: List[SpeciesAssessment]) -> None: ...


class ConsoleNotifier:
    """Prints events to stdout. Useful for debugging / proof it works."""

    async def notify_sighting(self, threat: Threat) -> None:
        print(f"[sighting] {threat.summary_line()}", flush=True)

    async def notify_alert(self, a: SpeciesAssessment) -> None:
        print(f"[ALERT] {a.common_name or a.scientific_name} — {a.reason}", flush=True)

    async def notify_assessments(self, assessments: List[SpeciesAssessment]) -> None:
        threat = sum(1 for a in assessments if a.track == "threat")
        new = sum(1 for a in assessments if a.track == "new")
        alerts = sum(1 for a in assessments if a.priority == "ALERT")
        print(f"[assessments] {threat} threat / {new} new / {alerts} alert", flush=True)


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

    async def notify_alert(self, a: SpeciesAssessment) -> None:
        await self._broadcast("alert", a.to_dict())

    async def notify_assessments(self, assessments: List[SpeciesAssessment]) -> None:
        await self._broadcast(
            "assessments",
            {
                "assessments": [a.to_dict() for a in assessments],
                "assessed_at": assessments[0].assessed_at if assessments else "",
            },
        )

    @property
    def client_count(self) -> int:
        return len(self._subscribers)


class EmailNotifier:
    """Sends ALERT emails over SMTP. Off unless config.email.enabled.

    Individual sightings and assessment broadcasts are intentionally NOT
    emailed (too noisy). SMTP is blocking, so we run it in a thread to avoid
    stalling the event loop.
    """

    def __init__(self, cfg: EmailConfig) -> None:
        self.cfg = cfg

    async def notify_sighting(self, threat: Threat) -> None:
        return  # deliberately silent for single sightings

    async def notify_assessments(self, assessments: List[SpeciesAssessment]) -> None:
        return

    async def notify_alert(self, a: SpeciesAssessment) -> None:
        if not self.cfg.enabled or not self.cfg.recipients:
            return
        await asyncio.to_thread(self._send_sync, self._build_message(a))

    def _build_message(self, a: SpeciesAssessment) -> EmailMessage:
        name = a.common_name or a.scientific_name
        msg = EmailMessage()
        msg["Subject"] = f"[Invasive species ALERT] {name} — {a.reason}"
        msg["From"] = self.cfg.from_address or self.cfg.username
        msg["To"] = ", ".join(self.cfg.recipients)
        lines = [
            f"{name} ({a.scientific_name}): {a.reason}",
            "",
            "Category: " + ("Known threat" if a.track == "threat" else "Potential threat"),
            f"Recent observations: {a.recent_count}",
            f"All-time observations: {a.all_time_count}",
            f"Confirmed (research grade): {a.confirmed_count}; "
            f"unconfirmed: {a.unconfirmed_count}",
        ]
        if a.threat_source:
            lines.append(f"Threat source: {a.threat_source}")
        if a.latest_observation_url:
            lines.append(f"Latest observation: {a.latest_observation_url}")
        if a.center_lat is not None and a.center_lng is not None:
            lines.append(
                f"Map: https://www.google.com/maps?q={a.center_lat:.5f},{a.center_lng:.5f}"
            )
        msg.set_content("\n".join(lines) + "\n")
        return msg

    def _send_sync(self, msg: EmailMessage) -> None:
        with smtplib.SMTP(self.cfg.smtp_host, self.cfg.smtp_port, timeout=30) as s:
            if self.cfg.use_tls:
                s.starttls()
            if self.cfg.username:
                s.login(self.cfg.username, self.cfg.password)
            s.send_message(msg)
