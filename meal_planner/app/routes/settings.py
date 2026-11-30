from fastapi import APIRouter, Request

from ..web import render

router = APIRouter()


@router.get("/settings")
async def settings_page(request: Request):
    llm = request.app.state.llm
    ai_info = {"provider": llm.provider_label, "model": llm.model} if llm else None
    return render(request, "settings.html", active="settings", ai_info=ai_info)
