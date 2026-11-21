"""Herramientas del agente, sus esquemas y su ejecución validada."""

from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.advice.engine import (
    build_advice,
    evaluate_activity,
    find_best_day,
)
from app.advice.errors import AdviceError
from app.advice.models import (
    ActivityId,
    ActivityVerdict,
    AdviceKind,
    BestDayResult,
    Confidence,
)
from app.agent.prompts import MONTHS_ES, WEEKDAYS_ES
from app.clients.weather_api import (
    DEFAULT_HOURLY_HOURS,
    MAX_FORECAST_DAYS,
    MAX_HOURLY_HOURS,
    Location,
    WeatherApi,
    WeatherApiError,
)

LOCATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "Ubicación: una ciudad o un par completo de coordenadas, nunca ambas."
    ),
    "properties": {
        "city": {
            "type": "string",
            "description": "Nombre de la ciudad, por ejemplo Madrid.",
        },
        "lat": {
            "type": "number",
            "description": "Latitud en grados decimales.",
        },
        "lon": {
            "type": "number",
            "description": "Longitud en grados decimales.",
        },
        "label": {
            "type": "string",
            "description": "Texto opcional para mostrar la ubicación.",
        },
    },
    "additionalProperties": False,
}

MAX_HISTORY_DAYS = 31


class CurrentWeatherArgs(BaseModel):
    """Argumentos de get_current_weather."""

    model_config = ConfigDict(extra="forbid")

    location: Location


class ForecastArgs(BaseModel):
    """Argumentos de get_forecast."""

    model_config = ConfigDict(extra="forbid")

    location: Location
    days: int = Field(default=5, ge=1, le=MAX_FORECAST_DAYS)


class HourlyArgs(BaseModel):
    """Argumentos de get_hourly_forecast."""

    model_config = ConfigDict(extra="forbid")

    location: Location
    hours: int = Field(
        default=DEFAULT_HOURLY_HOURS,
        ge=1,
        le=MAX_HOURLY_HOURS,
    )


class HistoryArgs(BaseModel):
    """Argumentos de get_history."""

    model_config = ConfigDict(extra="forbid")

    location: Location
    start_date: date
    end_date: date


class AdviceArgs(BaseModel):
    """Argumentos de las herramientas de consejos."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    location: Location
    target_date: date | None = Field(default=None, alias="date")


class WateringArgs(BaseModel):
    """Argumentos de get_watering_advice, que no acepta fecha."""

    model_config = ConfigDict(extra="forbid")

    location: Location


class ActivityArgs(BaseModel):
    """Argumentos de get_activity_advice."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    location: Location
    activity: ActivityId
    target_date: date = Field(alias="date")


class BestDayArgs(BaseModel):
    """Argumentos de find_best_day."""

    model_config = ConfigDict(extra="forbid")

    location: Location
    activity: ActivityId
    start_date: date
    end_date: date
    top_n: int = Field(default=3, ge=1, le=MAX_FORECAST_DAYS)


VERDICT_LABELS = {
    ActivityVerdict.IDEAL.value: "ideal",
    ActivityVerdict.ACCEPTABLE.value: "aceptable",
    ActivityVerdict.NOT_RECOMMENDED.value: "no recomendable",
}


def _format_date_label(
    value: str,
    *,
    reference_date: date | None = None,
) -> str:
    """Formatea una fecha sin repetir el mes o el año cuando son obvios."""
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return value

    reference = reference_date or date.today()
    label = f"{WEEKDAYS_ES[parsed.weekday()]} {parsed.day}"
    if parsed.year != reference.year:
        return f"{label} de {MONTHS_ES[parsed.month - 1]} de {parsed.year}"
    if parsed.month != reference.month:
        return f"{label} de {MONTHS_ES[parsed.month - 1]}"
    return label


def _add_date_labels(
    value: Any,
    *,
    reference_date: date | None = None,
) -> None:
    """Agrega etiquetas cortas a fechas y veredictos para el modelo."""
    if isinstance(value, list):
        for item in value:
            _add_date_labels(item, reference_date=reference_date)
        return

    if not isinstance(value, dict):
        return

    for key, item in list(value.items()):
        if key in {"date", "target_date", "start", "end"} and isinstance(item, str):
            value[f"{key}_label"] = _format_date_label(
                item,
                reference_date=reference_date,
            )
        elif key == "verdict" and isinstance(item, str):
            label = VERDICT_LABELS.get(item)
            if label:
                value["verdict_label"] = label
        elif isinstance(item, (dict, list)):
            _add_date_labels(item, reference_date=reference_date)


def _drop_low_confidence(
    result: BestDayResult,
    top_n: int,
) -> BestDayResult:
    """Descarta los días de confianza baja antes de responder."""
    reliable = [
        evaluation
        for evaluation in result.ranking
        if evaluation.confidence != Confidence.LOW
    ]
    ranking = reliable[:top_n]
    caveats = list(result.caveats)
    if not reliable:
        caveats.append("No hay días con pronóstico confiable en el rango pedido.")

    return result.model_copy(
        update={
            "ranking": ranking,
            "has_acceptable_day": any(
                evaluation.verdict != ActivityVerdict.NOT_RECOMMENDED
                for evaluation in reliable
            ),
            "caveats": caveats,
        }
    )


def _history_summary(days: list[Any]) -> dict[str, int | float]:
    """Resume el histórico para evitar que el modelo haga aritmética."""
    count = len(days)
    return {
        "days": count,
        "total_precipitation_mm": round(
            sum(day.precipitation_mm for day in days),
            1,
        ),
        "rainy_days": sum(1 for day in days if day.precipitation_mm > 0),
        "avg_temp_c": round(sum(day.temp_c for day in days) / count, 1),
        "avg_max_c": round(sum(day.temp_max_c for day in days) / count, 1),
        "avg_min_c": round(sum(day.temp_min_c for day in days) / count, 1),
        "max_wind_kmh": round(max(day.wind_speed_kmh for day in days), 1),
    }


def _function(
    name: str,
    description: str,
    parameters: dict[str, Any],
) -> dict[str, Any]:
    """Envuelve un esquema en el formato de herramientas de OpenAI."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": parameters,
        },
    }


_DATE_SCHEMA = {
    "type": "string",
    "format": "date",
    "description": "Fecha en formato YYYY-MM-DD.",
}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    _function(
        "get_current_weather",
        "Devuelve el clima actual normalizado de una ubicación.",
        {
            "type": "object",
            "properties": {"location": LOCATION_SCHEMA},
            "required": ["location"],
            "additionalProperties": False,
        },
    ),
    _function(
        "get_forecast",
        "Devuelve el pronóstico diario de una ubicación.",
        {
            "type": "object",
            "properties": {
                "location": LOCATION_SCHEMA,
                "days": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_FORECAST_DAYS,
                    "description": "Cantidad de días de pronóstico.",
                },
            },
            "required": ["location"],
            "additionalProperties": False,
        },
    ),
    _function(
        "get_hourly_forecast",
        (
            "Devuelve el pronóstico por hora de una ubicación, desde la hora "
            "local actual. Usalo para preguntas sobre una franja del día "
            "(mañana, tarde, noche) o las próximas horas."
        ),
        {
            "type": "object",
            "properties": {
                "location": LOCATION_SCHEMA,
                "hours": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_HOURLY_HOURS,
                    "description": (
                        "Cantidad de horas a devolver. Usá 48 si la consulta "
                        "cruza al día siguiente."
                    ),
                },
            },
            "required": ["location"],
            "additionalProperties": False,
        },
    ),
    _function(
        "get_history",
        (
            "Devuelve el histórico diario de una ubicación entre dos fechas "
            "pasadas, inclusive. Usalo para ayer, anteayer, la semana pasada "
            "o el mes pasado. No hay detalle horario histórico."
        ),
        {
            "type": "object",
            "properties": {
                "location": LOCATION_SCHEMA,
                "start_date": _DATE_SCHEMA,
                "end_date": _DATE_SCHEMA,
            },
            "required": ["location", "start_date", "end_date"],
            "additionalProperties": False,
        },
    ),
    _function(
        "get_umbrella_advice",
        "Devuelve el consejo determinista de paraguas para una fecha.",
        {
            "type": "object",
            "properties": {
                "location": LOCATION_SCHEMA,
                "date": _DATE_SCHEMA,
            },
            "required": ["location"],
            "additionalProperties": False,
        },
    ),
    _function(
        "get_clothing_advice",
        "Devuelve el consejo determinista de ropa y abrigo para una fecha.",
        {
            "type": "object",
            "properties": {
                "location": LOCATION_SCHEMA,
                "date": _DATE_SCHEMA,
            },
            "required": ["location"],
            "additionalProperties": False,
        },
    ),
    _function(
        "get_watering_advice",
        "Devuelve el consejo determinista de riego para hoy.",
        {
            "type": "object",
            "properties": {"location": LOCATION_SCHEMA},
            "required": ["location"],
            "additionalProperties": False,
        },
    ),
    _function(
        "get_activity_advice",
        "Evalúa una actividad concreta en una fecha.",
        {
            "type": "object",
            "properties": {
                "location": LOCATION_SCHEMA,
                "activity": {
                    "type": "string",
                    "enum": [activity.value for activity in ActivityId],
                    "description": "Actividad a evaluar.",
                },
                "date": _DATE_SCHEMA,
            },
            "required": ["location", "activity", "date"],
            "additionalProperties": False,
        },
    ),
    _function(
        "find_best_day",
        "Devuelve el ranking de mejores días para una actividad en un rango.",
        {
            "type": "object",
            "properties": {
                "location": LOCATION_SCHEMA,
                "activity": {
                    "type": "string",
                    "enum": [activity.value for activity in ActivityId],
                    "description": "Actividad a evaluar.",
                },
                "start_date": _DATE_SCHEMA,
                "end_date": _DATE_SCHEMA,
                "top_n": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_FORECAST_DAYS,
                    "description": "Cantidad de días en el ranking.",
                },
            },
            "required": ["location", "activity", "start_date", "end_date"],
            "additionalProperties": False,
        },
    ),
]

TOOL_ARG_MODELS: dict[str, type[BaseModel]] = {
    "get_current_weather": CurrentWeatherArgs,
    "get_forecast": ForecastArgs,
    "get_hourly_forecast": HourlyArgs,
    "get_history": HistoryArgs,
    "get_umbrella_advice": AdviceArgs,
    "get_clothing_advice": AdviceArgs,
    "get_watering_advice": WateringArgs,
    "get_activity_advice": ActivityArgs,
    "find_best_day": BestDayArgs,
}


async def execute_tool(
    name: str,
    arguments_json: str,
    client: WeatherApi,
    *,
    comfort_offset_c: float = 0.0,
    reference_date: date | None = None,
) -> dict[str, Any]:
    """Valida los argumentos, ejecuta la herramienta y devuelve JSON."""
    arg_model = TOOL_ARG_MODELS.get(name)
    if arg_model is None:
        return {"error": f"Herramienta desconocida: {name}"}

    try:
        args = arg_model.model_validate_json(arguments_json)
    except ValidationError:
        return {"error": f"Argumentos inválidos para {name}"}

    try:
        if name == "get_current_weather":
            result = await client.get_current(args.location)
        elif name == "get_forecast":
            result = await client.get_forecast(args.location, days=args.days)
        elif name == "get_hourly_forecast":
            result = await client.get_hourly(args.location, hours=args.hours)
        elif name == "get_history":
            reference = reference_date or date.today()
            if args.start_date > args.end_date:
                raise ValueError("start_date no puede ser posterior a end_date")
            if args.end_date > reference:
                raise ValueError("el histórico solo admite fechas hasta hoy")
            if (args.end_date - args.start_date).days + 1 > MAX_HISTORY_DAYS:
                raise ValueError(
                    f"el histórico admite hasta {MAX_HISTORY_DAYS} días por consulta"
                )
            result = await client.get_history(
                args.location,
                args.start_date,
                args.end_date,
            )
        elif name == "get_umbrella_advice":
            result = await build_advice(
                AdviceKind.UMBRELLA,
                args.location,
                client,
                target_date=args.target_date,
            )
        elif name == "get_clothing_advice":
            result = await build_advice(
                AdviceKind.CLOTHING,
                args.location,
                client,
                target_date=args.target_date,
                comfort_offset_c=comfort_offset_c,
            )
        elif name == "get_watering_advice":
            result = await build_advice(
                AdviceKind.WATERING,
                args.location,
                client,
            )
        elif name == "get_activity_advice":
            result = await evaluate_activity(
                args.activity,
                args.location,
                client,
                args.target_date,
            )
        elif name == "find_best_day":
            candidates = await find_best_day(
                args.activity,
                args.location,
                client,
                args.start_date,
                args.end_date,
                top_n=MAX_FORECAST_DAYS,
            )
            result = _drop_low_confidence(candidates, args.top_n)
        else:
            return {"error": f"Herramienta desconocida: {name}"}
    except (AdviceError, WeatherApiError, ValueError) as exc:
        return {"error": str(exc)}

    data = result.model_dump(mode="json")
    if name == "get_history":
        data["range"] = {
            "start": args.start_date.isoformat(),
            "end": args.end_date.isoformat(),
        }
        data["summary"] = _history_summary(result.days)
    _add_date_labels(data, reference_date=reference_date)
    return data
