"""Cookbook: list + filters, detail, editor, AI generator, drafts."""

from __future__ import annotations

from typing import Optional

from pydantic import ValidationError
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, Response

from ..llm import LLMError
from ..photos import MAX_BYTES, PhotoError
from ..repositories import persons as persons_repo
from ..repositories import recipes as recipes_repo
from ..repositories import settings as settings_repo
from ..repositories import slots as slots_repo
from ..schemas import MAIN_PROTEINS, MEAL_TYPES, RecipeRequest
from ..services import batch, importer, nutrition
from ..services.cookbook import (
    RecipeFilter,
    filter_recipes,
    form_to_values,
    recipe_to_form,
    values_to_recipe,
)
from ..web import hx_redirect, render, toast

router = APIRouter()


def _float(value: Optional[str]) -> Optional[float]:
    try:
        return float(value.replace(",", ".")) if value and value.strip() else None
    except ValueError:
        return None


def _filter_from_query(request: Request) -> RecipeFilter:
    q = request.query_params
    meal_type = q.get("meal_type", "")
    main_protein = q.get("main_protein", "")
    status = q.get("status", "")
    max_time = _float(q.get("max_time"))
    return RecipeFilter(
        q=q.get("q", "")[:100],
        meal_type=meal_type if meal_type in MEAL_TYPES else "",
        main_protein=main_protein if main_protein in MAIN_PROTEINS else "",
        min_protein=_float(q.get("min_protein")),
        max_time=int(max_time) if max_time is not None else None,
        favorites=q.get("favorites") == "on",
        status=status if status in ("saved", "draft", "hidden") else "",
    )


def _list_context(request: Request) -> dict:
    f = _filter_from_query(request)
    with request.app.state.db.connection() as conn:
        recipes = filter_recipes(recipes_repo.list_recipes(conn), f)
    return {"recipes": recipes, "filter": f, "photos": request.app.state.photos.versions()}


@router.get("/cookbook")
def cookbook_page(request: Request):
    return render(request, "cookbook.html", active="cookbook", **_list_context(request))


@router.get("/cookbook/list")
def cookbook_list(request: Request):
    return render(request, "_recipe_list.html", **_list_context(request))


@router.get("/cookbook/add")
def cookbook_add_sheet(request: Request, mode: str = ""):
    """The 'Přidat' sheet: choose how to add a recipe, then the AI or import form in the same sheet."""
    if mode not in ("ai", "import") or request.app.state.llm is None:
        mode = ""
    return render(request, "_add_sheet.html", mode=mode)


# --- AI generator ----------------------------------------------------------------------------

def _protein_target(conn, meal_type: str) -> float:
    persons = persons_repo.list_persons(conn)
    shares = settings_repo.load(conn).effective_slot_protein_share
    slot_types = {
        "breakfast": ["breakfast"],
        "snack": ["snack_am", "snack_pm"],
        "main": ["lunch", "dinner"],
        "light": ["dinner"],
    }
    return max(nutrition.slot_reference_target(persons, shares, st) for st in slot_types[meal_type])


@router.post("/cookbook/ai")
async def cookbook_ai(
    request: Request,
    meal_type: str = Form(...),
    main_protein: str = Form(""),
    max_time: str = Form(""),
    hint: str = Form(""),
    batch: str = Form(""),
):
    llm = request.app.state.llm
    if llm is None:
        return render(request, "_ai_error.html", headers=toast("AI je vypnutá (chybí API klíč).", "error"))
    if meal_type not in MEAL_TYPES:
        raise HTTPException(422)
    max_minutes = _float(max_time)
    db = request.app.state.db
    with db.connection() as conn:
        household = settings_repo.load(conn)
        req = RecipeRequest(
            batch_friendly=meal_type == "main" and batch == "on",
            food_style=household.food_style,
            disliked_ingredients=list(household.disliked_ingredients),
            meal_type=meal_type,
            protein_target_g=round(_protein_target(conn, meal_type), 1),
            main_protein=main_protein if main_protein in MAIN_PROTEINS else None,
            max_total_time_mins=int(max_minutes) if max_minutes and 5 <= max_minutes <= 600 else None,
            hint=hint.strip()[:300],
            avoid_titles=recipes_repo.titles(conn),
        )
    try:
        draft = await llm.generate_recipe(req)
    except LLMError as exc:
        return render(request, "_ai_error.html", headers=toast(str(exc), "error"))
    with db.connection() as conn:
        recipe_id = recipes_repo.create(conn, draft, status="draft", source="ai")
    return hx_redirect(request, f"/cookbook/{recipe_id}/edit")


MAX_IMPORT_TEXT = 20_000


@router.post("/cookbook/import")
async def cookbook_import(
    request: Request,
    url: str = Form(""),
    text: str = Form(""),
    meal_type: str = Form(""),
):
    """A recipe the user already knows: from a link or pasted text, via AI, into the editor."""
    llm = request.app.state.llm
    if llm is None:
        return render(request, "_ai_error.html", headers=toast("Import potřebuje AI (chybí API klíč).", "error"))
    url, text = url.strip(), text.strip()
    if bool(url) == bool(text):
        return render(request, "_ai_error.html", headers=toast("Vložte buď odkaz, nebo text receptu.", "error"))
    if len(text) > MAX_IMPORT_TEXT:
        return render(request, "_ai_error.html", headers=toast("Text je příliš dlouhý.", "error"))
    try:
        if text:
            source = importer.source_from_text(text)
        else:
            page = await importer.fetch_page(request.app.state.http, url, request.app.state.url_resolver)
            source = importer.page_to_source(page)
        prompt_text = source.prompt_text()
        if len(prompt_text) < 40:
            raise importer.ImportFailed("Na stránce se nenašel žádný recept.")
        draft = await llm.extract_recipe(
            prompt_text, meal_type if meal_type in MEAL_TYPES else None, check=importer.make_check(source)
        )
        recipe_in = importer.finalize(draft, source, url)
    except (importer.ImportFailed, LLMError) as exc:
        return render(request, "_ai_error.html", headers=toast(str(exc), "error"))
    except ValidationError:
        return render(request, "_ai_error.html",
                      headers=toast("Recept se nepodařilo převést. Zkuste to prosím znovu.", "error"))
    with request.app.state.db.connection() as conn:
        recipe_id = recipes_repo.create(conn, recipe_in, status="draft", source="ai")
    return hx_redirect(request, f"/cookbook/{recipe_id}/edit")


# --- Editor ------------------------------------------------------------------------------------

@router.get("/cookbook/new")
def new_recipe(request: Request, meal_type: str = "main"):
    values = recipe_to_form(meal_type=meal_type if meal_type in MEAL_TYPES else "main")
    return render(request, "recipe_form.html", active="cookbook", values=values, recipe=None, errors=[])


@router.post("/cookbook/new")
async def create_recipe(request: Request):
    values = form_to_values(await request.form())
    recipe_in, errors = values_to_recipe(values)
    if errors:
        return render(request, "_recipe_form.html", values=values, recipe=None, errors=errors)
    with request.app.state.db.connection() as conn:
        recipe_id = recipes_repo.create(conn, recipe_in, status="saved", source="manual")
    return hx_redirect(request, f"/cookbook/{recipe_id}")


def _get_or_404(conn, recipe_id: int):
    recipe = recipes_repo.get(conn, recipe_id)
    if recipe is None:
        raise HTTPException(404)
    return recipe


@router.get("/cookbook/{recipe_id:int}")
def recipe_detail(request: Request, recipe_id: int):
    with request.app.state.db.connection() as conn:
        recipe = _get_or_404(conn, recipe_id)
        used_in = slots_repo.using_recipe(conn, recipe_id)
        persons = persons_repo.list_persons(conn)
    return render(
        request, "recipe_detail.html", active="cookbook",
        recipe=recipe, used_in=used_in, persons=persons,
        photo_version=request.app.state.photos.versions().get(recipe_id),
    )


@router.get("/cookbook/{recipe_id:int}/edit")
def edit_recipe(request: Request, recipe_id: int):
    with request.app.state.db.connection() as conn:
        recipe = _get_or_404(conn, recipe_id)
    return render(
        request, "recipe_form.html", active="cookbook",
        values=recipe_to_form(recipe), recipe=recipe, errors=[],
    )


@router.post("/cookbook/{recipe_id:int}/edit")
async def update_recipe(request: Request, recipe_id: int):
    form = await request.form()
    values = form_to_values(form)
    with request.app.state.db.connection() as conn:
        recipe = _get_or_404(conn, recipe_id)
        recipe_in, errors = values_to_recipe(values)
        if errors:
            return render(request, "_recipe_form.html", values=values, recipe=recipe, errors=errors)
        recipes_repo.update(conn, recipe_id, recipe_in)
        if form.get("action") == "publish" and recipe.status == "draft":
            recipes_repo.set_status(conn, recipe_id, "saved")
    return hx_redirect(request, f"/cookbook/{recipe_id}")


@router.post("/cookbook/{recipe_id:int}/publish")
def publish_recipe(request: Request, recipe_id: int):
    with request.app.state.db.connection() as conn:
        _get_or_404(conn, recipe_id)
        recipes_repo.set_status(conn, recipe_id, "saved")
    return hx_redirect(request, f"/cookbook/{recipe_id}")


def _rating(value: str):
    """'1'..'5' -> int, '' or '0' -> None (clear). Anything else -> 422."""
    value = (value or "").strip()
    if value in ("", "0"):
        return None
    if value.isdigit() and 1 <= int(value) <= 5:
        return int(value)
    raise HTTPException(422)


@router.post("/cookbook/{recipe_id:int}/rate")
def rate_recipe(request: Request, recipe_id: int, rating: str = Form("")):
    with request.app.state.db.connection() as conn:
        _get_or_404(conn, recipe_id)
        recipes_repo.set_rating(conn, recipe_id, _rating(rating))
    return hx_redirect(request, f"/cookbook/{recipe_id}")


@router.post("/cookbook/{recipe_id:int}/favorite")
def toggle_favorite(request: Request, recipe_id: int):
    with request.app.state.db.connection() as conn:
        recipe = _get_or_404(conn, recipe_id)
        recipes_repo.set_favorite(conn, recipe_id, not recipe.is_favorite)
    return hx_redirect(request, f"/cookbook/{recipe_id}")


@router.post("/cookbook/{recipe_id:int}/hidden")
def set_hidden(request: Request, recipe_id: int, hidden: str = Form("1")):
    with request.app.state.db.connection() as conn:
        _get_or_404(conn, recipe_id)
        recipes_repo.set_hidden(conn, recipe_id, hidden == "1")
    return hx_redirect(request, f"/cookbook/{recipe_id}")


@router.post("/cookbook/{recipe_id:int}/delete")
def delete_recipe(request: Request, recipe_id: int):
    with request.app.state.db.connection() as conn:
        _get_or_404(conn, recipe_id)
        for slot in slots_repo.using_recipe(conn, recipe_id):
            current = slots_repo.get_by_id(conn, slot.id)  # may be gone with its source
            if current:
                batch.clear_slot(conn, current)
        recipes_repo.delete(conn, recipe_id)
    request.app.state.photos.delete(recipe_id)
    return hx_redirect(request, "/cookbook")


# --- Photos ------------------------------------------------------------------------------------

@router.get("/photos/{recipe_id:int}")
def recipe_photo(request: Request, recipe_id: int):
    found = request.app.state.photos.get(recipe_id)
    if found is None:
        raise HTTPException(404)
    path, content_type = found
    # URLs carry ?v=<mtime>, so the browser may cache them for long.
    return FileResponse(path, media_type=content_type, headers={"Cache-Control": "private, max-age=31536000"})


@router.post("/cookbook/{recipe_id:int}/photo")
async def upload_photo(request: Request, recipe_id: int):
    with request.app.state.db.connection() as conn:
        _get_or_404(conn, recipe_id)
    # Refuse oversized bodies before parsing (and spooling) them.
    length = request.headers.get("content-length", "")
    if not length.isdigit():
        return Response(status_code=411, headers=toast("Fotku se nepodařilo nahrát.", "error"))
    if int(length) > MAX_BYTES + 64 * 1024:
        return Response(status_code=413, headers=toast("Fotka je moc velká (max. 8 MB).", "error"))
    form = await request.form(max_files=1, max_fields=5)
    upload = form.get("photo")
    if upload is None or not hasattr(upload, "read"):
        return Response(status_code=400, headers=toast("Chybí fotka.", "error"))
    data = await upload.read(MAX_BYTES + 1)
    try:
        request.app.state.photos.save(recipe_id, data)
    except PhotoError as exc:
        return Response(status_code=400, headers=toast(str(exc), "error"))
    return Response(status_code=204)


@router.post("/cookbook/{recipe_id:int}/photo/delete")
def delete_photo(request: Request, recipe_id: int):
    request.app.state.photos.delete(recipe_id)
    return hx_redirect(request, f"/cookbook/{recipe_id}")

