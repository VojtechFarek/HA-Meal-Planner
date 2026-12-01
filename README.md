# HA-Meal-Planner

Home Assistant add-on repository with **Jídelníček**, a high-protein meal planner,
cookbook and Rohlik.cz shopping-list exporter for a 2-person household. The UI is in Czech.

- Weekly plan (breakfast, 2 snacks, lunch, dinner) with per-person protein targets
- Batch cooking on the household's cooking days, leftovers on the others; portable breakfasts on work days
- Cookbook with photos; optional AI drafts (OpenAI or Mistral) that you save to grow the cookbook
- Fridge-aware shopping list, exported as text for Rohlik.cz's AI shopping assistant
- Home Assistant sensors: today's meals, tomorrow's prep, protein per person

## Install in Home Assistant

Add this repository URL in **Settings → Add-ons → Add-on Store → ⋮ → Repositories**:

```
https://github.com/VojtechFarek/HA-Meal-Planner
```

Then install **Jídelníček**. See [meal_planner/DOCS.md](meal_planner/DOCS.md).

## Development

Requires Python 3.12.

```sh
python -m venv .venv
.venv/bin/pip install -r meal_planner/requirements-dev.txt   # Windows: .venv\Scripts\pip

cd meal_planner
MEALPLANNER_DEV=1 MEALPLANNER_DEV_INGRESS=/fake-ingress ../.venv/bin/uvicorn app.main:app --reload --port 8099
# open http://localhost:8099/fake-ingress/

../.venv/bin/python -m pytest
```

Dev mode (`MEALPLANNER_DEV=1`) stores data in `dev-data/` (gitignored), reads options
from `dev-data/options.json` or `MEALPLANNER_LLM_PROVIDER` / `MEALPLANNER_LLM_API_KEY` /
`MEALPLANNER_LLM_MODEL` / `MEALPLANNER_LOG_LEVEL`, and turns off the source-IP check.
Without an API key, dev mode uses an offline mock AI; set `MEALPLANNER_NO_AI=1` to try
the no-AI mode instead. Home Assistant is replaced by an in-memory fake; see what it
received at `/dev/ha-states` (dev mode only).

### CSS

`meal_planner/app/static/app.css` is compiled Tailwind v4 and is committed, so the
Docker build needs no Node. After changing templates, rebuild it from the repo root
with the [Tailwind standalone CLI](https://github.com/tailwindlabs/tailwindcss/releases):

```sh
tailwindcss -i tailwind/input.css -o meal_planner/app/static/app.css --minify
```

### CI

Every pull request runs [.github/workflows/ci.yml](.github/workflows/ci.yml): the test suite
(Python 3.12), a check that the committed `app.css` matches the templates, and a Docker
build of the add-on for amd64 and aarch64. Make these required checks for `main`.

### Docker (local build)

```sh
docker build --build-arg BUILD_FROM=ghcr.io/home-assistant/amd64-base-python:3.12-alpine3.24-2026.10.3 -t meal_planner meal_planner
```

## License

See [LICENSE](LICENSE).
