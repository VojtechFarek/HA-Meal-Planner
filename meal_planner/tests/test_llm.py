"""LLM layer: validation, retry with feedback, providers over a mocked transport."""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest

from app.config import Config
from app.llm import LLMError, create_llm_client
from app.llm.base import parse_draft
from app.llm.mistral import MistralClient
from app.llm.mock import MockLLMClient
from app.llm.openai import OpenAIClient
from app.llm.prompts import recipe_json_schema, user_prompt
from app.schemas import RecipeDraft, RecipeRequest

API_KEY = "sk-test-SECRET-123"


def run(coro):
    return asyncio.run(coro)


def _req(**overrides) -> RecipeRequest:
    data = {"meal_type": "main", "protein_target_g": 40}
    data.update(overrides)
    return RecipeRequest(**data)


def _valid_json(**overrides) -> str:
    draft = {
        "title": "Krůtí nudličky se zeleninou",
        "meal_type": "main",
        "servings": 2,
        "prep_time_mins": 10,
        "cook_time_mins": 15,
        "protein_per_serving_g": 48,
        "calories_per_serving": 610,
        "main_protein": "kruta",
        "tags": ["rychlé"],
        "batch_friendly": False,
        "instructions": "1. Orestujte maso.\n2. Přidejte zeleninu.",
        "advance_prep": [],
        "ingredients": [
            {"name": "Krůtí prsa", "quantity": 400, "unit": "g", "category": "maso_ryby"},
            {"name": "Paprika", "quantity": 2, "unit": "ks", "category": "zelenina_ovoce"},
        ],
    }
    draft.update(overrides)
    return json.dumps(draft, ensure_ascii=False)


# --- Mock client ---------------------------------------------------------------------

@pytest.mark.parametrize("meal_type", ["breakfast", "snack", "main"])
def test_mock_returns_valid_draft(meal_type):
    draft = run(MockLLMClient().generate_recipe(_req(meal_type=meal_type, protein_target_g=20)))
    assert isinstance(draft, RecipeDraft)
    assert draft.meal_type == meal_type
    assert draft.servings == 2


def test_mock_is_deterministic_and_respects_request():
    req = _req(fresh_meat_allowed=False, protein_target_g=45, avoid_titles=["Cizrnové kari se skyrem"])
    a = run(MockLLMClient().generate_recipe(req))
    b = run(MockLLMClient().generate_recipe(req))
    assert a == b
    assert not a.is_fresh_meat_fish
    assert a.protein_per_serving_g >= 45
    assert a.title == "Cizrnové kari se skyrem (2. varianta)"


# --- Validation + retry ----------------------------------------------------------------

def test_retry_after_invalid_json_feeds_error_back():
    client = MockLLMClient(responses=["{not json", _valid_json()])
    draft = run(client.generate_recipe(_req()))
    assert draft.title == "Krůtí nudličky se zeleninou"
    assert len(client.calls) == 2
    retry_messages = client.calls[1]
    assert retry_messages[-2] == {"role": "assistant", "content": "{not json"}
    assert "did not pass validation" in retry_messages[-1]["content"]


def test_retry_after_schema_violation_mentions_field():
    bad = _valid_json(ingredients=[{"name": "Mouka", "quantity": 1, "unit": "kg", "category": "trvanlive"}])
    client = MockLLMClient(responses=[bad, _valid_json()])
    run(client.generate_recipe(_req()))
    assert "ingredients.0.unit" in client.calls[1][-1]["content"]


def test_two_failures_raise_llm_error():
    client = MockLLMClient(responses=["nope", '{"title": "x"}'])
    with pytest.raises(LLMError) as exc:
        run(client.generate_recipe(_req()))
    assert len(client.calls) == 2
    assert "AI" in str(exc.value)


@pytest.mark.parametrize(
    "req_overrides, draft_overrides, expected",
    [
        ({"avoid_titles": ["krůtí  NUDLIČKY se zeleninou"]}, {}, "already exists"),
        ({"fresh_meat_allowed": False}, {}, "maso_ryby"),
        ({"protein_target_g": 60}, {}, "below the target"),
        ({"max_total_time_mins": 20}, {}, "exceeds 20"),
    ],
)
def test_request_rules_trigger_retry(req_overrides, draft_overrides, expected):
    ok = _valid_json(title="Jiný recept", protein_per_serving_g=70, prep_time_mins=5, cook_time_mins=5,
                     ingredients=[{"name": "Tofu", "quantity": 400, "unit": "g", "category": "mlecne_vejce"}])
    client = MockLLMClient(responses=[_valid_json(**draft_overrides), ok])
    draft = run(client.generate_recipe(_req(**req_overrides)))
    assert draft.title == "Jiný recept"
    assert expected in client.calls[1][-1]["content"]


def test_wrong_meal_type_is_corrected():
    draft = parse_draft(_valid_json(meal_type="snack"), _req(meal_type="main"))
    assert draft.meal_type == "main"


def test_protein_tolerance():
    # 0.85 x 50 = 42.5 -> 43 g passes
    parse_draft(_valid_json(protein_per_serving_g=43), _req(protein_target_g=50))


def test_one_call_at_a_time():
    client = MockLLMClient(delay_s=0.02)
    active = 0
    max_active = 0
    original = client._complete

    async def tracking(messages, req):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            return await original(messages, req)
        finally:
            active -= 1

    client._complete = tracking

    async def main():
        await asyncio.gather(*(client.generate_recipe(_req()) for _ in range(3)))

    run(main())
    assert max_active == 1


# --- JSON schema & prompt ----------------------------------------------------------------

def _walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def test_schema_is_strict_and_self_contained():
    schema = recipe_json_schema()
    assert "$defs" not in schema
    assert "title" in schema["properties"]
    for node in _walk(schema):
        assert "$ref" not in node
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
    unit = schema["properties"]["ingredients"]["items"]["properties"]["unit"]
    assert unit["enum"] == ["g", "ml", "ks"]


def test_user_prompt_contents():
    text = user_prompt(_req(
        main_protein="ryba", avoid_main_proteins=["kure"], fresh_meat_allowed=False,
        max_total_time_mins=30, hint="něco s rybou", avoid_titles=["Losos"],
    ))
    for fragment in ("alespoň 40 g", "ryba", "kuřecí (kure)", "maso_ryby", "30 minut", "něco s rybou", "Losos"):
        assert fragment in text


# --- Providers over a mocked HTTP transport --------------------------------------------------

def _chat_response(content: str) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


def _http(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    "cls, url, default_model",
    [
        (OpenAIClient, "https://api.openai.com/v1/chat/completions", "gpt-4o-mini"),
        (MistralClient, "https://api.mistral.ai/v1/chat/completions", "mistral-small-latest"),
    ],
)
def test_provider_request_shape(cls, url, default_model):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_chat_response(_valid_json()))

    async def main():
        async with _http(handler) as http:
            return await cls(API_KEY, "", http=http).generate_recipe(_req())

    draft = run(main())
    assert draft.main_protein == "kruta"
    (request,) = seen
    assert str(request.url) == url
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    body = json.loads(request.content)
    assert body["model"] == default_model
    assert body["messages"][0]["role"] == "system"
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["strict"] is True
    assert fmt["json_schema"]["schema"] == recipe_json_schema()
    assert body["temperature"] == 0.7  # inventing recipes; imports use 0
    assert "source_text" not in json.dumps(fmt["json_schema"]["schema"])


def test_provider_custom_model_and_retry():
    responses = [_chat_response("{bad"), _chat_response(_valid_json())]
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=responses.pop(0))

    async def main():
        async with _http(handler) as http:
            return await OpenAIClient(API_KEY, "gpt-custom", http=http).generate_recipe(_req())

    run(main())
    assert [b["model"] for b in bodies] == ["gpt-custom", "gpt-custom"]
    assert len(bodies[1]["messages"]) == 4


@pytest.mark.parametrize(
    "status, body, fragment",
    [
        (401, {"error": {"message": f"Incorrect API key provided: {API_KEY}", "code": "invalid_api_key"}}, "API klíč"),
        (429, {"error": {"type": "rate_limit"}}, "později"),
        (500, "oops", "Zkuste"),
    ],
)
def test_http_errors_never_leak_key(status, body, fragment, caplog):
    def handler(request):
        if isinstance(body, dict):
            return httpx.Response(status, json=body)
        return httpx.Response(status, text=body)

    async def main():
        async with _http(handler) as http:
            await MistralClient(API_KEY, http=http).generate_recipe(_req())

    caplog.set_level(logging.DEBUG)
    with pytest.raises(LLMError) as exc:
        run(main())
    assert fragment in str(exc.value)
    assert API_KEY not in str(exc.value)
    assert API_KEY not in caplog.text


def test_timeout_and_network_errors():
    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    def broken(request):
        raise httpx.ConnectError("down", request=request)

    async def call(handler):
        async with _http(handler) as http:
            await OpenAIClient(API_KEY, http=http).generate_recipe(_req())

    with pytest.raises(LLMError, match="včas"):
        run(call(timeout))
    with pytest.raises(LLMError, match="spojit"):
        run(call(broken))


def test_refusal_and_bad_shape():
    def refusal(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": None, "refusal": "no"}}]})

    def bad_shape(request):
        return httpx.Response(200, json={"unexpected": True})

    async def call(handler):
        async with _http(handler) as http:
            await OpenAIClient(API_KEY, http=http).generate_recipe(_req())

    with pytest.raises(LLMError, match="odmítla"):
        run(call(refusal))
    with pytest.raises(LLMError):
        run(call(bad_shape))


def test_client_repr_hides_key():
    assert API_KEY not in repr(OpenAIClient(API_KEY))


# --- Factory ---------------------------------------------------------------------------------

def test_factory(tmp_path):
    assert create_llm_client(Config(data_dir=tmp_path)) is None
    assert isinstance(create_llm_client(Config(dev_mode=True, use_mock_llm=True)), MockLLMClient)
    assert isinstance(create_llm_client(Config(llm_provider="mistral", llm_api_key="k")), MistralClient)
    client = create_llm_client(Config(llm_provider="openai", llm_api_key="k", llm_model="gpt-x"))
    assert isinstance(client, OpenAIClient) and client.model == "gpt-x"
