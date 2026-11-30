from fastapi import APIRouter, Request

from ..web import render

router = APIRouter()


@router.get("/cookbook")
async def cookbook_page(request: Request):
    return render(request, "cookbook.html", active="cookbook")
