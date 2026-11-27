# Weather Assistant

Asistente conversacional que responde preguntas de clima en lenguaje natural y devuelve consejos accionables. Combina reglas deterministas con un LLM que interpreta, elige herramientas y redacta; las decisiones no las toma el modelo.

[![CI](https://github.com/FabricioPorcelli/weather-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/FabricioPorcelli/weather-assistant/actions/workflows/ci.yml)

**Proyecto en vivo:** [weather.fabricioporcelli.com.ar](https://weather.fabricioporcelli.com.ar/) · **Cómo está hosteado:** [portfolio.fabricioporcelli.com.ar/projects/homelab.html](https://portfolio.fabricioporcelli.com.ar/projects/homelab.html)

El chat es una parte opcional del dashboard: si el asistente no está disponible, el clima y el pronóstico siguen funcionando.

## La idea

La parte interesante no es el chat, sino separar decisión de redacción. Paraguas, ropa, riego y actividades se resuelven con reglas explícitas y testeables. El LLM solo traduce la pregunta, pide datos y explica el resultado.

Así las respuestas son auditables, consistentes y no dependen de que el modelo recuerde un umbral.

El cliente del LLM es propio y compatible con cualquier API de Chat Completions: el proveedor se cambia solo con variables de entorno.

## Qué hace

- Consejos de paraguas, ropa y riego para una ciudad o coordenadas.
- Evaluación de actividades al aire libre y cálculo del mejor día de un rango.
- Chat con streaming SSE, sesiones e historial persistido.
- Feedback de comodidad que ajusta el consejo de ropa.
- CLI para probar el agente sin frontend.

## Arquitectura

```text
weather-dashboard
   │  mensaje + ubicación
   ▼
weather-assistant ──> weather-api ──> Visual Crossing
   │
   ├─ SSE ──────────> dashboard
   ├─ PostgreSQL: sesiones, mensajes y tool calls
   ├─ Redis: rate limiting
   └─ LLM: tool calling + streaming
```

## Cómo funciona

1. El dashboard envía un mensaje y la ubicación elegida.
2. El agente arma el contexto y llama al LLM con las herramientas disponibles.
3. El LLM elige una herramienta; el backend valida sus argumentos y ejecuta reglas o consultas de clima.
4. El resultado vuelve al modelo, que redacta la respuesta final.
5. La respuesta se transmite por SSE y la sesión queda guardada en PostgreSQL.

## API

| Método | Endpoint | Qué devuelve |
|---|---|---|
| GET | `/v1/health` | Estado del servicio |
| GET | `/v1/advice/{kind}` | Consejo sin LLM: `umbrella`, `clothing` o `watering` |
| GET | `/v1/activities/{activity}/evaluate` | Evaluación de una actividad en una fecha |
| GET | `/v1/activities/{activity}/best-day` | Ranking de mejores días de un rango |
| POST | `/v1/chat` | Chat con streaming SSE |
| POST | `/v1/feedback` | Ajuste de comodidad para el consejo de ropa |

Los endpoints de consejos y actividades aceptan `city` o `lat`/`lon`.

## Chat

```bash
curl -N -X POST http://localhost:8100/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"¿Llevo paraguas en Rosario?","location":{"city":"Rosario"}}'
```

El stream emite `session`, `tool_call`, `advice`, `token`, `done` y `error`. El dashboard usa `fetch` + `ReadableStream` porque `EventSource` no permite POST.

## Reglas

Las reglas y umbrales viven en `app/advice/rules_config.py`, no en el prompt. Hay perfiles para paraguas, ropa, riego y cuatro actividades: `outdoor_event`, `outdoor_exercise`, `exterior_painting` y `drying_laundry`.

Cada respuesta incluye veredicto, motivos con cifras, fecha objetivo, fuentes de datos y limitaciones. Si un dato no alcanza, se muestra el `caveat` en lugar de inventar una conclusión.

## Desarrollo local

Requiere Python 3.13, PostgreSQL, Redis y [weather-api](https://github.com/FabricioPorcelli/weather-api) disponible en `http://localhost:8000`.

```bash
cp .env.example .env          # completar LLM_API_KEY, DATABASE_URL y REDIS_URL
pip install -r requirements.txt -r requirements-dev.txt
alembic upgrade head
uvicorn app.main:app --reload --port 8100
```

Abrí `http://localhost:8100/docs`.

El despliegue completo —dashboard, API, assistant, PostgreSQL y Redis— corre en contenedores Docker sobre un servidor propio. La infraestructura está explicada en el [portfolio](https://portfolio.fabricioporcelli.com.ar/projects/homelab.html).

## Calidad

- 313 tests sin red, Docker ni claves: `respx` simula las respuestas HTTP.
- Evals con 60 casos; la corrida publicada usa 11 casos representativos y obtuvo 11/11 con `openai/gpt-oss-120b`.
- GitHub Actions ejecuta lint y tests; los evals reales se lanzan manualmente para no gastar cuota.

```bash
pytest -q
ruff check .
```

## Stack

Python 3.13 · FastAPI · Pydantic · SQLAlchemy async · PostgreSQL · Redis · httpx · Docker · pytest · ruff

## Repos relacionados

- [weather-api](https://github.com/FabricioPorcelli/weather-api): clima, pronóstico, histórico y caché.
- [weather-dashboard](https://github.com/FabricioPorcelli/weather-dashboard): mapa, clima y chat.

## Sobre el proyecto

Proyecto de portfolio para practicar APIs, agentes con tool calling y despliegue self-hosted. La infraestructura está explicada en el [portfolio](https://portfolio.fabricioporcelli.com.ar/projects/homelab.html).
