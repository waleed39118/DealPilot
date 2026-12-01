"""Unauthenticated endpoints: health probes and the one-click unsubscribe page."""

from __future__ import annotations

from html import escape

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import HTMLResponse

from app.api.deps import get_services
from app.api.ops import opt_out
from app.compliance.unsubscribe import read_token
from app.services import Services

router = APIRouter()


@router.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
async def ready(services: Services = Depends(get_services)) -> dict[str, str]:
    try:
        await services.pool.fetchval("select 1")
    except Exception as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable") from exc
    return {"status": "ready", "mode": services.settings.app_mode.value}


_PAGE = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>body{{font-family:system-ui,sans-serif;background:#f4fbff;color:#0b3a53;display:flex;
min-height:100vh;align-items:center;justify-content:center;margin:0;padding:16px}}
main{{background:#fff;border-radius:16px;padding:32px;max-width:420px;text-align:center;
box-shadow:0 8px 30px rgba(11,58,83,.08)}}button{{background:#0ea5e9;color:#fff;border:0;
border-radius:12px;padding:14px 24px;font-size:16px;cursor:pointer}}
p.en{{direction:ltr;color:#476a7e}}</style></head><body><main>{content}</main></body></html>"""


def _page(title: str, content: str, code: int = 200) -> HTMLResponse:
    return HTMLResponse(_PAGE.format(title=escape(title), content=content), status_code=code)


@router.get("/u/{token}", response_class=HTMLResponse)
async def unsubscribe_page(token: str, services: Services = Depends(get_services)) -> HTMLResponse:
    if read_token(services.unsubscribe_key, token) is None:
        return _page("رابط غير صالح", "<h1>رابط غير صالح</h1><p class='en'>Invalid link.</p>", 404)
    form = (
        f"<h1>إلغاء الاشتراك</h1><p>اضغط للتأكيد وعدم استلام رسائل أخرى.</p>"
        f"<p class='en'>Click to confirm you want no further messages.</p>"
        f"<form method='post' action='/u/{escape(token)}'><button type='submit'>"
        f"تأكيد / Confirm</button></form>"
    )
    return _page("إلغاء الاشتراك", form)


@router.post("/u/{token}", response_class=HTMLResponse)
async def unsubscribe(token: str, services: Services = Depends(get_services)) -> HTMLResponse:
    ids = read_token(services.unsubscribe_key, token)
    if ids is None:
        return _page("رابط غير صالح", "<h1>رابط غير صالح</h1><p class='en'>Invalid link.</p>", 404)
    tenant_id, prospect_id = ids
    prospect = await services.prospects.get(tenant_id, prospect_id)
    if prospect is not None:
        await opt_out(services, prospect, reason="unsubscribed via email link")
    return _page(
        "تم إلغاء الاشتراك",
        "<h1>تم إلغاء اشتراكك</h1><p>لن تصلك رسائل أخرى منا.</p>"
        "<p class='en'>You have been unsubscribed and will not hear from us again.</p>",
    )
