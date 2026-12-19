"""Validated API records. Decimal strings are the boundary, never binary floats."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal, get_args
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    StrictBool,
    field_validator,
    model_validator,
)

NutrientName = Literal[
    "kcal", "protein", "carbohydrates", "fat", "saturates", "sugars", "fibre", "salt"
]
NUTRIENT_NAMES: tuple[NutrientName, ...] = get_args(NutrientName)
METRIC_UNITS = {
    "g": ("mass", Decimal(1)),
    "kg": ("mass", Decimal(1000)),
    "ml": ("volume", Decimal(1)),
    "l": ("volume", Decimal(1000)),
}


def decimal_string(value: Decimal) -> str:
    """Canonical plain notation, preserving all meaningful decimal places."""
    if value == 0:
        return "0"
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def parse_decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, str) and len(value) <= 128:
        if not re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.\d+)?", value):
            raise ValueError("Use a plain decimal string, such as '180' or '0.5'.")
        try:
            parsed = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("Invalid decimal.") from exc
    else:
        raise ValueError("Decimal values must be strings, not JSON numbers.")
    if not parsed.is_finite() or parsed.copy_abs() > Decimal("1e36"):
        raise ValueError("Decimal must be finite and within the supported range.")
    if len(decimal_string(parsed)) > 128:
        raise ValueError("Decimal precision exceeds the supported range.")
    return parsed


DecimalValue = Annotated[
    Decimal, BeforeValidator(parse_decimal), PlainSerializer(decimal_string, return_type=str)
]
PositiveDecimal = Annotated[DecimalValue, Field(gt=0, le=Decimal("1e9"))]
NonnegativeDecimal = Annotated[DecimalValue, Field(ge=0)]
Identifier = Annotated[str, Field(min_length=1, max_length=100)]
Revision = Annotated[int, Field(ge=1, strict=True)]


def clean_unit(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Unit must be a string.")
    unit = value.strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9 _-]{0,31}", unit):
        raise ValueError("Use a short unit name, such as g, ml, pack or piece.")
    return unit


Unit = Annotated[str, BeforeValidator(clean_unit)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Nutrients(Record):
    kcal: NonnegativeDecimal | None = None
    protein: NonnegativeDecimal | None = None
    carbohydrates: NonnegativeDecimal | None = None
    fat: NonnegativeDecimal | None = None
    saturates: NonnegativeDecimal | None = None
    sugars: NonnegativeDecimal | None = None
    fibre: NonnegativeDecimal | None = None
    salt: NonnegativeDecimal | None = None


class Conversion(Record):
    unit: Unit
    amount: PositiveDecimal
    basis_amount: PositiveDecimal


class Serving(Record):
    quantity: PositiveDecimal
    unit: Unit


def unit_group(unit: str) -> str:
    return f"metric:{METRIC_UNITS[unit][0]}" if unit in METRIC_UNITS else f"named:{unit}"


class FoodInput(Record):
    name: str = Field(min_length=1, max_length=200)
    brand: str = Field(default="", max_length=100)
    category: str = Field(default="", max_length=100)
    preparation: str = Field(default="", max_length=300)
    aliases: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(
        default_factory=list, max_length=30
    )
    basis_amount: PositiveDecimal
    basis_unit: Unit
    nutrients: Nutrients
    conversions: list[Conversion] = Field(default_factory=list, max_length=30)
    usual_serving: Serving | None = None

    @model_validator(mode="after")
    def validate_food(self) -> FoodInput:
        if self.nutrients.kcal is None:
            raise ValueError("Kcal is required before a food can enter the catalogue.")
        groups = {unit_group(self.basis_unit)}
        for conversion in self.conversions:
            group = unit_group(conversion.unit)
            if group in groups:
                raise ValueError(
                    "Conversions must not duplicate a unit or an implicit metric scale."
                )
            groups.add(group)
        if self.usual_serving and unit_group(self.usual_serving.unit) not in groups:
            raise ValueError("The usual serving needs a saved conversion to the nutrition basis.")
        if len({alias.casefold() for alias in self.aliases}) != len(self.aliases):
            raise ValueError("Aliases must be unique.")
        return self


class Food(FoodInput):
    id: Identifier
    revision: Revision
    archived: StrictBool = False


class FoodUpdate(FoodInput):
    revision: Revision


class LineInput(Record):
    food_id: Identifier
    quantity: PositiveDecimal | None = None
    unit: Unit | None = None
    entry_id: Identifier | None = None


class ReviewedLine(Record):
    food_id: Identifier
    food_revision: Revision
    quantity: PositiveDecimal
    unit: Unit
    entry_id: Identifier | None = None
    entry_revision: Revision | None = None


class PreviewLine(ReviewedLine):
    food_name: str
    brand: str
    nutrients: Nutrients


class PreviewRequest(Record):
    date: date
    items: list[LineInput] = Field(min_length=1, max_length=100)


class Preview(Record):
    date: date
    items: list[PreviewLine]
    totals: Nutrients
    incomplete: list[str]


class ConfirmRequest(Record):
    request_id: UUID
    date: date
    items: list[ReviewedLine] = Field(min_length=1, max_length=100)


class Entry(Record):
    id: Identifier
    revision: Revision
    batch_id: Identifier
    date: date
    food_id: Identifier
    food_revision: Revision
    food_name: str
    brand: str
    quantity: PositiveDecimal
    unit: Unit
    nutrients: Nutrients
    created_at: AwareDatetime


class StoredEntry(Entry):
    source_snapshot: Food


class EntryUpdate(Record):
    revision: Revision
    date: date
    food_id: Identifier
    food_revision: Revision
    quantity: PositiveDecimal
    unit: Unit


class RemainingTargets(Record):
    """Signed differences from optional goals, distinct from nutrition facts."""

    kcal: DecimalValue | None = None
    protein: DecimalValue | None = None
    carbohydrates: DecimalValue | None = None
    fat: DecimalValue | None = None
    saturates: DecimalValue | None = None
    sugars: DecimalValue | None = None
    fibre: DecimalValue | None = None
    salt: DecimalValue | None = None


Direction = Literal["min", "max"]


class Directions(Record):
    kcal: Direction = "max"
    protein: Direction = "min"
    carbohydrates: Direction = "max"
    fat: Direction = "min"
    saturates: Direction = "max"
    sugars: Direction = "max"
    fibre: Direction = "min"
    salt: Direction = "max"


class Goal(Record):
    value: NonnegativeDecimal | None
    direction: Direction


class GoalPatch(Record):
    effective_from: date | None = None
    changes: dict[NutrientName, Goal] = Field(min_length=1)


class GoalConfirmation(Record):
    preview_id: UUID


class GoalPreview(GoalConfirmation):
    revision: Revision
    effective_from: date
    old: dict[NutrientName, Goal]
    new: dict[NutrientName, Goal]


class Progress(Record):
    status: Literal["short_by", "met", "remaining", "over_by", "unknown"]
    amount: NonnegativeDecimal | None
    incomplete: bool


class GoalReport(Record):
    # Old confirmation receipts omit these derived fields.
    goals: Nutrients = Field(default_factory=Nutrients)
    directions: Directions = Field(default_factory=Directions)
    remaining: RemainingTargets = Field(default_factory=RemainingTargets)
    progress: dict[str, Progress] = Field(default_factory=dict)


class Day(GoalReport):
    date: date
    entries: list[Entry]
    totals: Nutrients
    incomplete: list[str]


class Summary(GoalReport):
    date: date
    entries: int
    totals: Nutrients
    incomplete: list[str]


class Settings(Record):
    revision: Revision = 1
    timezone: str = "Europe/London"
    goals: Nutrients = Field(default_factory=Nutrients)
    directions: Directions = Field(default_factory=Directions)
    effective_from: date | None = None

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Use an IANA timezone, such as Europe/London.") from exc
        return value


class SettingsUpdate(Settings):
    revision: Revision
    goals: Nutrients


class StoredSettings(Settings):
    # Each date changes only the named nutrients.
    history: dict[date, dict[NutrientName, Goal]] = Field(default_factory=dict)

    def date_legacy_goals(self) -> bool:
        """Anchor undated targets to the first release with goal history."""
        if self.goals == Nutrients():
            return False
        start = self.effective_from or date(2026, 12, 19)
        changes = self.history.setdefault(start, {})
        for key in NUTRIENT_NAMES:
            value = getattr(self.goals, key)
            if value is not None and key not in changes:
                changes[key] = Goal(value=value, direction=getattr(self.directions, key))
        self.goals = Nutrients()
        self.effective_from = None
        return True

    def at(self, when: date) -> Settings:
        goals = self.goals.model_copy()
        directions = self.directions.model_copy()
        for start in sorted(self.history):
            if start > when:
                break
            for key, goal in self.history[start].items():
                setattr(goals, key, goal.value)
                setattr(directions, key, goal.direction)
        return Settings(
            revision=self.revision,
            timezone=self.timezone,
            goals=goals,
            directions=directions,
            effective_from=when,
        )


class Receipt(Record):
    request_id: UUID
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    result: Day
    entry_ids: list[Identifier] = Field(min_length=1, max_length=100)
    undone: StrictBool = False


class ExportData(Record):
    schema_version: Literal[1] = 1
    exported_at: AwareDatetime
    foods: list[Food] = Field(max_length=100000)
    entries: list[StoredEntry] = Field(max_length=1000000)
    settings: StoredSettings
    receipts: list[Receipt] = Field(default_factory=list, max_length=1000000)


class RestorePreviewRequest(Record):
    data: ExportData


class RestoreRequest(RestorePreviewRequest):
    replace: Literal[True]
