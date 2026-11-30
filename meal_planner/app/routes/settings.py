from fastapi import APIRouter, Request
from pydantic import ValidationError

from ..repositories import settings as settings_repo
from ..web import render, toast

router = APIRouter()


def _ai_info(request: Request):
    llm = request.app.state.llm
    return {"provider": llm.provider_label, "model": llm.model} if llm else None


@router.get("/settings")
def settings_page(request: Request):
    with request.app.state.db.connection() as conn:
        household = settings_repo.load(conn)
    return render(
        request, "settings.html", active="settings",
        ai_info=_ai_info(request), household=household, errors=[],
    )


@router.post("/settings/cooking")
async def save_cooking(request: Request):
    """Cooking days, batch size and food preferences."""
    form = await request.form()

    def number(name: str):
        raw = (form.get(name) or "").strip()
        return raw if raw else None

    with request.app.state.db.connection() as conn:
        current = settings_repo.load(conn)
        data = current.model_dump()
        data.update(
            cooking_days=[int(d) for d in form.getlist("cooking_days") if str(d).isdigit()],
            quick_meal_max_mins=number("quick_meal_max_mins"),
            batch_max_leftovers=number("batch_max_leftovers"),
            leftover_max_days=number("leftover_max_days"),
            food_style=form.get("food_style") or "",
            disliked_ingredients=[x for x in (form.get("disliked_ingredients") or "").split(",") if x.strip()],
        )
        try:
            household = type(current).model_validate(data)
        except ValidationError:
            return render(
                request, "_cooking_settings.html", household=current,
                errors=["Některá hodnota je mimo povolený rozsah, nic se neuložilo."],
                headers=toast("Nastavení se neuložilo.", "error"),
            )
        settings_repo.save(conn, household)
    return render(request, "_cooking_settings.html", household=household, errors=[], headers=toast("Uloženo."))
