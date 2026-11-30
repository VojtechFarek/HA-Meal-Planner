from fastapi import APIRouter, Request

from ..web import render

router = APIRouter()


@router.get("/")
async def planner_page(request: Request):
    return render(request, "planner.html", active="planner")
