from fastapi import APIRouter, Request

from ..web import render

router = APIRouter()


@router.get("/shopping")
async def shopping_page(request: Request):
    return render(request, "shopping.html", active="shopping")
