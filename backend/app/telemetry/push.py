"""
Phone notifications through the Expo push service (APNs / FCM behind one API).

Only events that should reach the phone (approval needed, deal won, incidents, takeover…)
are sent, to every device registered by the tenant's members. Titles are Arabic (the
primary audience); the body is the event summary. Failures never affect the business
flow: the event bus isolates this sink, and the event is still in the live feed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from uuid import UUID

import httpx

from app.core.http import default_client, send_json
from app.telemetry.events import ActivityEvent, EventType

EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
_CHUNK = 100
TITLES_AR = {
    EventType.APPROVAL_REQUESTED: "مطلوب قرارك",
    EventType.DEAL_WON: "تم الفوز بصفقة",
    EventType.HUMAN_TAKEOVER: "استلمت المحادثة",
    EventType.INCIDENT_OPENED: "تنبيه من النظام",
    EventType.INCIDENT_UPDATED: "تحديث على تنبيه",
    EventType.INCIDENT_RESOLVED: "تم حل المشكلة تلقائياً",
    EventType.ACTION_FAILED: "تعذر تنفيذ إجراء",
    EventType.PROJECT_ANALYZED: "تحليل المشروع",
    EventType.PROSPECTS_FOUND: "البحث عن العملاء",
    EventType.MESSAGE_RECEIVED: "رد جديد من عميل",
    EventType.STAGE_CHANGED: "تحديث صفقة",
}

TokenLookup = Callable[[UUID], Awaitable[list[str]]]


class ExpoPushSink:
    name = "expo_push"

    def __init__(
        self,
        tokens: TokenLookup,
        *,
        access_token: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._tokens = tokens
        self._access_token = access_token
        self._client = client or default_client()

    async def publish(self, event: ActivityEvent) -> None:
        if not event.should_push or event.tenant_id is None:
            return
        tokens = await self._tokens(event.tenant_id)
        if not tokens:
            return
        title = TITLES_AR.get(event.type, "DealPilot")
        data = {
            "event_id": str(event.id),
            "code": event.code,
            "deal_id": str(event.deal_id) if event.deal_id else None,
        }
        headers = {"Accept": "application/json"}
        if self._access_token:
            headers["Authorization"] = f"Bearer {self._access_token}"
        for start in range(0, len(tokens), _CHUNK):
            batch = [
                {
                    "to": token,
                    "title": title,
                    "body": event.summary,
                    "data": data,
                    "sound": "default",
                    "priority": "high",
                }
                for token in tokens[start : start + _CHUNK]
            ]
            await send_json(
                self._client,
                "POST",
                EXPO_PUSH_URL,
                provider=self.name,
                redact=(self._access_token or "",),
                headers=headers,
                json=batch,
            )
