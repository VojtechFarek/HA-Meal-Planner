from fastapi import APIRouter, Request

from ..config import PROVIDER_LABELS
from ..web import render

router = APIRouter()


@router.get("/settings")
async def settings_page(request: Request):
    config = request.app.state.config
    ai_info = None
    if config.ai_enabled:
        ai_info = {
            "provider": PROVIDER_LABELS[config.llm_provider],
            "model": config.effective_model,
        }
    return render(request, "settings.html", active="settings", ai_info=ai_info)
