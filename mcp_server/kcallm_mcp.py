# /// script
# requires-python = ">=3.13"
# dependencies = ["mcp>=2.3,<3", "httpx>=0.28,<1"]
# ///
"""KcaLLM as tools for any MCP client (Claude Code, Codex, Claude Desktop).

The chat assistant does the fuzzy part: it understands "180 g potato and two mango packs" or
a photo of the scales, and picks foods from the catalogue. The KcaLLM backend keeps the
exact part: Decimal arithmetic, saved units, revision checks and idempotent saves.

Logging is always preview, then the user's yes, then confirm. `confirm_log` only accepts a
preview this server produced, and saves exactly what that preview showed.

Run: `uv run mcp_server/kcallm_mcp.py` (stdio). Configuration:
- KCALLM_URL: backend base URL (default https://app.vnmdev.com).
- KCALLM_API_KEY_FILE: file holding a write key (default ~/.config/kcallm/keys/claude),
  made by scripts/new-api-key.sh. No key is sent when the file is absent (local backend).
- KCALLM_TIMEZONE: for "today" (default Europe/London).
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

BASE_URL = os.getenv("KCALLM_URL", "https://app.vnmdev.com").rstrip("/")
KEY_FILE = Path(
    os.getenv("KCALLM_API_KEY_FILE", str(Path.home() / ".config/kcallm/keys/claude"))
).expanduser()
TIMEZONE = ZoneInfo(os.getenv("KCALLM_TIMEZONE", "Europe/London"))
NUTRIENTS = ("kcal", "protein", "carbohydrates", "fat", "saturates", "sugars", "fibre", "salt")
# Open Food Facts asks apps to identify themselves.
OFF_USER_AGENT = "KcaLLM/0.1 (personal food diary)"

INSTRUCTIONS = """KcaLLM is the user's food diary. Use it to log what they eat.
- Find foods with find_foods. Dictation mangles names: match on meaning, and ask when two
  foods fit. Never invent a food ID, quantity or nutrition value.
- Log with preview_log, show the user the lines and totals, and call confirm_log only after they
  say yes. undo_log reverses a whole confirmed batch.
- New product: read the label photo or use lookup_barcode, show the values per 100 g, and
  call add_food only after they approve them. Unknown nutrients stay null, never 0.
- Use saved units only (g, kg, ml, l, or a unit the food defines such as pack). Add a unit
  with add_unit once they confirm its weight.
- To change goals call set_goals to preview, show old and new values, directions and start
  date, then call confirm_goals only after explicit approval. Use the user's plan.
- Incomplete totals are lower bounds. Shortfalls and available amounts can be smaller,
  overages can be larger. Use progress for minimums and maximums.
- Dates are ISO (YYYY-MM-DD); omit for today in the UK."""

server = MCPServer("kcallm", instructions=INSTRUCTIONS)
previews: dict[str, dict[str, Any]] = {}


def today() -> str:
    return datetime.now(TIMEZONE).date().isoformat()


def check_date(value: str | None) -> str:
    if value is None:
        return today()
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise ToolError("Use an ISO date such as 2026-12-17.") from exc


def headers() -> dict[str, str]:
    key = os.getenv("KCALLM_API_KEY") or (
        KEY_FILE.read_text().strip() if KEY_FILE.is_file() else ""
    )
    return {"Authorization": f"Bearer {key}"} if key else {}


async def api(method: str, path: str, **kwargs: Any) -> Any:
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=20) as client:
        try:
            response = await client.request(method, f"/api{path}", headers=headers(), **kwargs)
        except httpx.HTTPError as exc:
            raise ToolError(f"KcaLLM is unreachable at {BASE_URL}: {exc}") from exc
    if response.status_code == 204:
        return None
    if response.is_redirect:
        raise ToolError("KcaLLM sent a sign-in redirect: the API key is missing or not routed.")
    try:
        body = response.json()
    except ValueError as exc:
        raise ToolError(f"KcaLLM returned HTTP {response.status_code} without JSON.") from exc
    if response.status_code >= 400:
        error = body.get("error") if isinstance(body, dict) else None
        detail = error["message"] if isinstance(error, dict) else body
        raise ToolError(f"KcaLLM refused ({response.status_code}): {detail}")
    return body


def units(food: dict[str, Any]) -> list[str]:
    basis = food["basis_unit"]
    return [f"1 {c['unit']} = {c['basis_amount']} {basis}" for c in food["conversions"]]


def compact_food(food: dict[str, Any]) -> dict[str, Any]:
    nutrients = food["nutrients"]
    return {
        "id": food["id"],
        "name": food["name"],
        "brand": food["brand"],
        "preparation": food["preparation"],
        "aliases": food["aliases"],
        "per": f"{food['basis_amount']} {food['basis_unit']}",
        "kcal": nutrients["kcal"],
        "protein": nutrients["protein"],
        "carbohydrates": nutrients["carbohydrates"],
        "fat": nutrients["fat"],
        "units": units(food),
        "usual_serving": food["usual_serving"],
    }


def words(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9]+", text.lower()) if len(word) > 1}


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
async def find_foods(query: str = "") -> dict[str, Any]:
    """Search the saved catalogue by name, brand or alias. An empty query lists every food
    by name. Results include the units each food accepts."""
    foods = await api("GET", "/foods")
    if not query.strip():
        return {"foods": [{"id": f["id"], "name": f["name"], "brand": f["brand"]} for f in foods]}
    wanted = words(query)
    scored = []
    for food in foods:
        haystack = " ".join([food["name"], food["brand"], *food["aliases"]]).lower()
        score = sum(1 for word in wanted if word in haystack)
        if score:
            scored.append((score, food))
    scored.sort(key=lambda pair: -pair[0])
    matches = [compact_food(food) for _, food in scored[:15]]
    note = "" if matches else "No match. Try other words, or an empty query to list all foods."
    return {"matches": matches, "note": note}


def goal_progress(day: dict[str, Any]) -> dict[str, Any]:
    """Pair each verdict with its direction and the backend's unsigned margin."""
    labels = {"short_by": "short", "over_by": "over"}
    progress = {}
    for key, item in day["progress"].items():
        gap = day["remaining"][key]
        progress[key] = {
            "direction": day["directions"][key],
            "status": labels.get(item["status"], item["status"]),
            "by": gap.removeprefix("-") if gap is not None else None,
            "incomplete": item["incomplete"],
        }
    return progress


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
async def get_day(date: str | None = None) -> dict[str, Any]:
    """Read the diary and per-goal progress. Use status and by for the verdict.
    A minimum is met or short. A maximum has remaining room or is over.
    Unknown intake has no margin. Incomplete totals are lower bounds."""
    day = await api("GET", "/diary", params={"date": check_date(date)})
    return {
        "date": day["date"],
        "entries": [
            {
                "entry_id": e["id"],
                "batch": e["batch_id"],
                "food": e["food_name"] + (f" ({e['brand']})" if e["brand"] else ""),
                "amount": f"{e['quantity']} {e['unit']}",
                "kcal": e["nutrients"]["kcal"],
                "protein": e["nutrients"]["protein"],
            }
            for e in day["entries"]
        ],
        "totals": day["totals"],
        "goals": day["goals"],
        "directions": day["directions"],
        "progress": goal_progress(day),
        "remaining": day["remaining"],
        "incomplete": day["incomplete"],
    }


class GoalChange(BaseModel, extra="forbid"):
    value: str | None = Field(description="Decimal string in kcal or grams, null to clear")
    direction: Literal["min", "max"]


@server.tool()
async def set_goals(
    changes: dict[str, GoalChange], effective_from: str | None = None
) -> dict[str, Any]:
    """Preview daily goal changes from an ISO date (defaults to today in diary time).
    Keys: kcal, protein, carbohydrates, fat, saturates, sugars, fibre, salt. Omit unchanged
    goals. Show old and new values and directions, then wait for yes before confirm_goals.
    This tool never changes active goals."""
    body = {"changes": {name: goal.model_dump() for name, goal in changes.items()},
            "effective_from": check_date(effective_from) if effective_from else None}
    result = await api("POST", "/goals/preview", json=body)
    return {**result, "next": "Show the changes and date. Only after yes call confirm_goals."}


@server.tool(annotations=ToolAnnotations(idempotent_hint=True))
async def confirm_goals(preview_id: str) -> dict[str, Any]:
    """Save exactly the approved set_goals preview. On conflict preview and ask again."""
    result = await api("POST", "/goals/confirm", json={"preview_id": preview_id})
    return {"saved": True, **result}


class LogItem(BaseModel):
    food_id: str = Field(description="ID from find_foods")
    quantity: str = Field(description="Decimal string, e.g. '180' or '0.5'")
    unit: str = Field(description="g, kg, ml, l or a unit the food defines, e.g. pack")


@server.tool()
async def preview_log(items: list[LogItem], date: str | None = None) -> dict[str, Any]:
    """Calculate what logging these items would add. Saves nothing. Show the user the result
    and wait for their yes before confirm_log."""
    when = check_date(date)
    body = {"date": when, "items": [item.model_dump() for item in items]}
    result = await api("POST", "/preview", json=body)
    preview_id = str(uuid4())
    reviewed = [
        {k: line[k] for k in ("food_id", "food_revision", "quantity", "unit")}
        for line in result["items"]
    ]
    previews[preview_id] = {"date": when, "items": reviewed}
    return {
        "preview_id": preview_id,
        "date": when,
        "lines": [
            {
                "food": line["food_name"] + (f" ({line['brand']})" if line["brand"] else ""),
                "amount": f"{line['quantity']} {line['unit']}",
                **{n: line["nutrients"][n] for n in ("kcal", "protein", "carbohydrates", "fat")},
            }
            for line in result["items"]
        ],
        "totals": result["totals"],
        "incomplete": result["incomplete"],
        "next": "Show this to the user. Call confirm_log with this preview_id once they agree.",
    }


@server.tool(annotations=ToolAnnotations(idempotent_hint=True))
async def confirm_log(preview_id: str) -> dict[str, Any]:
    """Save a preview the user has approved. Retrying the same preview never logs it twice."""
    preview = previews.get(preview_id)
    if preview is None:
        raise ToolError("Unknown preview_id. Run preview_log again and show it to the user.")
    day = await api("POST", "/diary/confirm", json={"request_id": preview_id, **preview})
    return {
        "saved": True,
        "batch": preview_id,
        "date": day["date"],
        "totals": day["totals"],
        "goals": day["goals"],
        "directions": day["directions"],
        "progress": goal_progress(day),
        "remaining": day["remaining"],
        "incomplete": day["incomplete"],
        "undo": "undo_log with this batch reverses the whole batch.",
    }


@server.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=True))
async def undo_log(batch: str) -> dict[str, Any]:
    """Remove a whole confirmed batch, if none of its entries were edited since."""
    await api("POST", f"/batches/{batch}/undo")
    return {"undone": batch}


async def find_entry(entry_id: str, when: str) -> dict[str, Any]:
    day = await api("GET", "/diary", params={"date": when})
    for entry in day["entries"]:
        if entry["id"] == entry_id:
            return dict(entry)
    raise ToolError(f"No entry {entry_id} on {when}. Check get_day.")


@server.tool()
async def edit_entry(
    entry_id: str, quantity: str, unit: str, date: str | None = None
) -> dict[str, Any]:
    """Change the amount of one logged entry (same food). Confirm the change with the user."""
    when = check_date(date)
    entry = await find_entry(entry_id, when)
    body = {
        "revision": entry["revision"],
        "date": when,
        "food_id": entry["food_id"],
        "food_revision": entry["food_revision"],
        "quantity": quantity,
        "unit": unit,
    }
    updated = await api("PUT", f"/entries/{entry_id}", json=body)
    return {"entry_id": updated["id"], "amount": f"{updated['quantity']} {updated['unit']}"}


@server.tool(annotations=ToolAnnotations(destructive_hint=True))
async def delete_entry(entry_id: str, date: str | None = None) -> dict[str, Any]:
    """Delete one logged entry. Confirm with the user first."""
    when = check_date(date)
    entry = await find_entry(entry_id, when)
    await api("DELETE", f"/entries/{entry_id}", params={"revision": entry["revision"]})
    return {"deleted": entry_id, "food": entry["food_name"]}


class NewFood(BaseModel):
    name: str
    brand: str = ""
    category: str = ""
    preparation: str = Field("", description="e.g. raw, cooked, dry weight")
    aliases: list[str] = Field(default_factory=list, description="Other names they might say")
    basis_amount: str = Field("100", description="Nutrition is per this amount")
    basis_unit: str = Field("g", description="g or ml")
    nutrients: dict[str, str | None] = Field(
        description="kcal (required), protein, carbohydrates, fat, saturates, sugars, "
        "fibre, salt as decimal strings; null when unknown, never 0 as a guess"
    )
    pack_amount: str | None = Field(
        None, description="If they log it by the pack: one pack in basis units, e.g. '240'"
    )


@server.tool()
async def add_food(food: NewFood) -> dict[str, Any]:
    """Save a new catalogue food. Only after the user approved the label values you showed them."""
    nutrients = {name: food.nutrients.get(name) for name in NUTRIENTS}
    conversions = (
        [{"unit": "pack", "amount": "1", "basis_amount": food.pack_amount}]
        if food.pack_amount
        else []
    )
    body = food.model_dump(exclude={"pack_amount", "nutrients"}) | {
        "nutrients": nutrients,
        "conversions": conversions,
        "usual_serving": None,
    }
    saved = await api("POST", "/foods", json=body)
    return {"saved": compact_food(saved)}


@server.tool()
async def add_unit(food_id: str, unit: str, amount: str) -> dict[str, Any]:
    """Teach a food a named unit, e.g. unit 'pack' with amount '240' (in the food's basis
    unit, usually grams). Confirm the weight with the user first."""
    foods = await api("GET", "/foods")
    food = next((f for f in foods if f["id"] == food_id), None)
    if food is None:
        raise ToolError("Unknown food_id.")
    conversions = [c for c in food["conversions"] if c["unit"] != unit.strip().lower()]
    conversions.append({"unit": unit, "amount": "1", "basis_amount": amount})
    body = {k: v for k, v in food.items() if k not in {"id", "archived"}}
    body["conversions"] = conversions
    saved = await api("PUT", f"/foods/{food_id}", json=body)
    return {"food": saved["name"], "units": units(saved)}


def off_value(nutriments: dict[str, Any], key: str, scale: float = 1) -> str | None:
    value = nutriments.get(f"{key}_100g")
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    return format(round(value * scale, 3), "f").rstrip("0").rstrip(".") or "0"


@server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
async def lookup_barcode(barcode: str) -> dict[str, Any]:
    """Look up a barcode in Open Food Facts (crowd-sourced). Returns a draft per 100 g or
    100 ml to show the user; nothing is saved. The pack label beats this data if they differ."""
    if not re.fullmatch(r"\d{6,14}", barcode):
        raise ToolError("A barcode is 6 to 14 digits.")
    fields = "product_name,brands,quantity,nutriments,last_modified_t,nutrition_data_per"
    url = f"https://world.openfoodfacts.org/api/v2/product/{barcode}.json"
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": OFF_USER_AGENT}) as client:
        try:
            response = await client.get(url, params={"fields": fields})
        except httpx.HTTPError as exc:
            raise ToolError(f"Open Food Facts is unreachable: {exc}") from exc
    data = (
        response.json()
        if response.headers.get("content-type", "").startswith("application/json")
        else {}
    )
    product = data.get("product") if data.get("status") == 1 else None
    if not product:
        return {"found": False, "note": "Not in Open Food Facts. Use the label instead."}
    n = product.get("nutriments", {})
    modified = product.get("last_modified_t")
    return {
        "found": True,
        "source": f"Open Food Facts {barcode}",
        "last_edited": datetime.fromtimestamp(modified).date().isoformat() if modified else None,
        "pack_size": product.get("quantity"),
        "draft": {
            "name": product.get("product_name") or "",
            "brand": product.get("brands") or "",
            "basis_amount": "100",
            "basis_unit": "g",
            "nutrients": {
                "kcal": off_value(n, "energy-kcal"),
                "protein": off_value(n, "proteins"),
                "carbohydrates": off_value(n, "carbohydrates"),
                "fat": off_value(n, "fat"),
                "saturates": off_value(n, "saturated-fat"),
                "sugars": off_value(n, "sugars"),
                "fibre": off_value(n, "fiber"),
                "salt": off_value(n, "salt"),
            },
        },
        "note": "Crowd-sourced. Check against the label, and set ml if it is a drink.",
    }


if __name__ == "__main__":
    server.run()
