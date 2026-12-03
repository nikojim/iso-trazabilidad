#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "mcp>=2.3.0",
#     "httpx2>=2.16.0",
#     "openai>=3.63",
#     "python-dotenv>=1.0",
# ]
# ///
"""Prueba de punta a punta del MCP de ISO Trace con el LLM local de la organización.

Un LLM con API compatible con OpenAI (vLLM, o LiteLLM delante de vLLM) recibe las tools que
publica el MCP de ISO Trace, decide cuál llamar para cada pregunta, el script la ejecuta en el MCP
y le devuelve el resultado hasta que el modelo responde. Es el mismo bucle que tiene que
implementar el chatbot (docs/integracion-chatbot-mcp.md, sección 4.2), reducido a lo mínimo.

Comprueba, en orden:
  1. que el MCP responde con el token, publica las 4 tools y el contrato es 1.0 (sin LLM);
  2. que para cada pregunta de prueba el modelo elige la tool y los argumentos esperados, que la
     tool responde sin error y que el modelo termina con una respuesta. La pregunta «sin-tools»
     comprueba además que el LLM responde y no llama tools cuando no corresponde.

Uso (en el servidor; guía completa en docs/prueba-mcp-llm.md):
    uv run /opt/iso-trace/app/scripts/prueba_mcp_llm.py --env-file ~/prueba-mcp.env \\
        --code PR-SGS-410 --norma "SGSI ISO 27001"
    uv run .../prueba_mcp_llm.py --env-file ~/prueba-mcp.env --question "¿Quién cita al PR-SGS-410?"

Variables (del entorno o de los --env-file; las del entorno tienen prioridad):
    VLLM_BASE_URL    URL de la API OpenAI-compatible, por ejemplo https://gpu.empresa.local/v1
    VLLM_API_KEY     clave del LLM (si no hace falta, se manda "fake-key")
    MODEL_NAME       modelo a usar
    VLLM_VERIFY_SSL  false (por defecto: certificados corporativos), true, o la ruta a un CA bundle
    VLLM_TIMEOUT     segundos por pedido al LLM (por defecto 120), sin reintentos
    VLLM_MAX_TOKENS  tope de tokens por respuesta del LLM (por defecto 2048)
    VLLM_ENABLE_THINKING  false/true: apaga o prende el razonamiento de Qwen3 y similares
                     (chat_template_kwargs de vLLM); vacío: lo que traiga el modelo
    VLLM_PROXY       proxy para llegar al LLM, si el servidor no lo alcanza directo
                     (por ejemplo http://proxy.empresa.local:3128). El MCP va siempre directo
    ISO_MCP_URL      por defecto http://127.0.0.1:8765/mcp
    ISO_MCP_TOKEN    el mismo valor que ISO_MCP_TOKEN de /opt/iso-trace/app/.env

Salida: 0 si todo pasó, 1 si falló alguna pregunta, 2 si no se pudo conectar o falta configuración.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
import uuid
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
from dotenv import load_dotenv
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI

EXPECTED_TOOLS = {
    "get_document_citations",
    "get_document_citers",
    "get_citation_impact",
    "get_iso_trace_status",
}
SCHEMA_VERSION = "1.0"
MAX_TOOL_RESULT_CHARS = 30_000  # recorte del resultado que vuelve al modelo (sección 4.2)
UNKNOWN_CODE = "XX-ABC-999"
HEARTBEAT_SECONDS = 15  # aviso mientras se espera al LLM, para que no parezca colgado
CONNECT_TIMEOUT = 15.0  # para abrir la conexión con el LLM: si no conecta, es la red

# Adaptación del bloque de prompt de docs/integracion-chatbot-mcp.md (sección 6) para esta prueba,
# que no tiene búsqueda documental (RAG). El chatbot usa el bloque completo.
SYSTEM_PROMPT = """\
Sos un asistente corporativo. Respondés en español.

## Relaciones entre documentos (herramientas de ISO Trace)

Tenés herramientas que conocen las RELACIONES entre los documentos del sistema de gestión,
organizados por norma (por ejemplo «SGSI ISO 27001» o «SGSA ISO 20000»). Las citas pueden
cruzar de una norma a otra.
- get_document_citations: qué documentos CITA un documento.
- get_document_citers: qué documentos CITAN a un documento.
- get_citation_impact: si se modifica un documento, quiénes lo citan directa o
  indirectamente (impacto por citas), con la ruta.
- get_iso_trace_status: fecha de la última actualización de esos datos.

En esta conversación no tenés búsqueda documental: no podés responder sobre el CONTENIDO de
los documentos. Las preguntas sobre qué cita, quién cita o qué revisar si algo cambia se
responden SOLO con estas herramientas, nunca de memoria. Las preguntas que no tratan sobre
documentos se responden sin herramientas.

Cómo elegir la herramienta:
- «qué cita», «en qué se basa», «qué referencias tiene» → get_document_citations.
- «quién lo cita», «quién lo usa», «quién depende de él» → get_document_citers.
- «si cambio / modifico / actualizo X, qué reviso», «impacto» → get_citation_impact
  (profundidad 2 salvo que el usuario pida otra).
- «qué tan actualizados están los datos» → get_iso_trace_status.
- Si pide solo lo que cruza de norma, usá cross_norma_only=true. Si pide solo lo declarado
  formalmente, usá origins=["referencias"]; si pide solo lo mencionado en el texto,
  origins=["texto"]. Sin pedido expreso, no pases origins: vienen las dos.
- Si pide todas las menciones en el texto, incluidas las dudosas, usá min_confidence="baja".

Cómo identificar el documento:
- Si el usuario da un código, pasalo en `code`; si da un título, pasalo como `name`. Agregá
  `norma` solo si el usuario la nombró.
- Si la herramienta responde status "ambiguous", mostrá los candidatos (código, norma, título)
  y preguntá cuál; no elijas por tu cuenta. Si responde "not_found", decilo y ofrecé las
  sugerencias que traiga.

Cómo presentar:
- Empezá por el resumen: cuántos documentos y cuántos de otra norma.
- Listá «CÓDIGO — Título (Norma)», marcando «otra norma» cuando cross_norma sea verdadero.
- Distinguí «declarada en REFERENCIAS» (origin = referencias) de «mencionada en el texto»
  (origin = texto), con la página si viene («aprox.» en Word). Si una mención en el texto
  no está declarada en REFERENCIAS (declared_in_section = false), señalalo.
- En el impacto, separá directos e indirectos y mostrá la ruta (A → B: A cita a B).
- El impacto son POSIBLES documentos a revisar; nunca afirmes que hay que modificarlos.
- Usá solo códigos, títulos, normas y páginas que vinieron en las respuestas de las
  herramientas.
"""


class ConfigError(Exception):
    """Falta configuración o no se pudo conectar: la prueba no puede empezar (salida 2)."""


# ----------------------------------------------------------------------------- configuración


@dataclass(frozen=True)
class Config:
    llm_base_url: str
    llm_api_key: str
    model: str
    llm_verify: bool | str
    llm_timeout: float
    llm_max_tokens: int
    llm_thinking: bool | None
    llm_proxy: str | None
    mcp_url: str
    mcp_token: str


def load_config(env_files: list[Path]) -> Config:
    """Lee los .env indicados (o el .env del directorio actual) sin pisar el entorno."""
    for env_file in env_files:
        if not env_file.is_file():
            raise ConfigError(f"no existe el archivo {env_file}")
        load_dotenv(env_file, override=False)
    if not env_files:
        load_dotenv(override=False)

    missing = [name for name in ("VLLM_BASE_URL", "MODEL_NAME", "ISO_MCP_TOKEN") if not _env(name)]
    if missing:
        raise ConfigError(f"faltan variables: {', '.join(missing)} (ver docs/prueba-mcp-llm.md)")
    return Config(
        llm_base_url=_env("VLLM_BASE_URL"),
        llm_api_key=_env("VLLM_API_KEY") or "fake-key",
        model=_env("MODEL_NAME"),
        llm_verify=_verify_setting(_env("VLLM_VERIFY_SSL") or "false"),
        llm_timeout=float(_env("VLLM_TIMEOUT") or 120),
        llm_max_tokens=int(_env("VLLM_MAX_TOKENS") or 2048),
        llm_thinking=_optional_bool(_env("VLLM_ENABLE_THINKING")),
        llm_proxy=_env("VLLM_PROXY") or None,
        mcp_url=_env("ISO_MCP_URL") or "http://127.0.0.1:8765/mcp",
        mcp_token=_env("ISO_MCP_TOKEN"),
    )


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _optional_bool(value: str) -> bool | None:
    if not value:
        return None
    return value.lower() in ("true", "1", "yes", "si", "sí")


def _verify_setting(value: str) -> bool | str:
    """false/true, o la ruta a un CA bundle (lo más seguro con certificados corporativos)."""
    lowered = value.lower()
    if lowered in ("false", "0", "no"):
        # Igual que el script original: certificados corporativos sin CA instalada. httpx2 no
        # emite advertencias por esto (urllib3.disable_warnings no hace falta).
        return False
    if lowered in ("true", "1", "yes", "si", "sí"):
        return True
    return value


def disable_proxies() -> None:
    """Que las variables de proxy del servidor no se apliquen (como en el script original).

    El MCP es local y va siempre directo. Si el LLM solo se alcanza por el proxy, se indica
    explícitamente con VLLM_PROXY.
    """
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        os.environ[name] = ""
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "*"


# ----------------------------------------------------------------------------- MCP


async def connect_mcp(stack: AsyncExitStack, cfg: Config) -> Client:
    """Cliente MCP por Streamable HTTP con token (docs/integracion-chatbot-mcp.md, 4.1)."""
    headers = {"Authorization": f"Bearer {cfg.mcp_token}"}
    http = await stack.enter_async_context(
        httpx2.AsyncClient(headers=headers, timeout=30, trust_env=False)
    )
    # El SDK informa un 401 como un error genérico: se prueba el token antes de conectar.
    try:
        probe = await http.post(
            cfg.mcp_url,
            json={"jsonrpc": "2.0", "id": 0, "method": "ping"},
            headers={"Accept": "application/json, text/event-stream"},
        )
    except httpx2.HTTPError as exc:
        raise ConfigError(
            f"no se pudo conectar con el MCP en {cfg.mcp_url} ({type(exc).__name__}): "
            "¿está corriendo iso-trace-mcp? (systemctl status iso-trace-mcp)"
        ) from exc
    if probe.status_code == 401:
        raise ConfigError(f"el MCP en {cfg.mcp_url} rechazó el token (401): revisar ISO_MCP_TOKEN")
    if probe.status_code == 421:
        raise ConfigError("el MCP respondió 421: ISO_MCP_URL tiene que usar 127.0.0.1 o localhost")
    transport = streamable_http_client(cfg.mcp_url, http_client=http)
    return await stack.enter_async_context(Client(transport))


async def check_mcp(client: Client) -> tuple[list[Any], str]:
    """Las 4 tools publicadas y el estado de los datos (verificación de arranque, sección 4.4)."""
    tools = list((await client.list_tools()).tools)
    names = {tool.name for tool in tools}
    if missing := EXPECTED_TOOLS - names:
        raise ConfigError(f"el MCP no publica: {', '.join(sorted(missing))}")
    result = await client.call_tool("get_iso_trace_status", {})
    status = result.structured_content or {}
    if result.is_error or status.get("schema_version") != SCHEMA_VERSION:
        raise ConfigError(
            f"get_iso_trace_status falló o el contrato no es {SCHEMA_VERSION}: "
            f"{_error_text(result)}"
        )
    run = status.get("last_run") or {}
    normas = ", ".join(f"{n['name']} ({n['documents']})" for n in status.get("normas", []))
    summary = (
        f"{len(tools)} tools · grafo v{status.get('graph_version')} · "
        f"{status.get('documents')} documentos · última ingesta {run.get('id')} "
        f"({str(run.get('ended_at') or run.get('started_at') or '?')[:16]}) · normas: {normas}"
    )
    return tools, summary


async def check_document(client: Client, code: str, norma: str | None) -> str:
    """Verifica --code/--norma en el MCP, sin el LLM: un código mal copiado no es culpa del LLM."""
    arguments = {"code": code} | ({"norma": norma} if norma else {})
    result = await client.call_tool("get_document_citers", arguments)
    data = result.structured_content or {}
    if result.is_error:
        raise ConfigError(f"no se pudo verificar el documento {code}: {_error_text(result)}")
    candidates = ", ".join(
        f"{c.get('code')} ({c.get('norma')})" for c in (data.get("candidates") or [])[:8]
    )
    if data.get("status") == "not_found":
        hint = f" Parecidos: {candidates}." if candidates else ""
        raise ConfigError(
            f"--code {code}{f' --norma {norma!r}' if norma else ''} no existe en ISO Trace.{hint} "
            "Un código con citas lo muestra «iso-trace mcp check --remote» en el servidor"
        )
    if data.get("status") == "ambiguous":
        raise ConfigError(f"{code} existe en varias normas ({candidates}): indicar --norma")
    total = (data.get("summary") or {}).get("total", 0)
    if not total:
        return f"{data.get('message')} · ojo: nadie lo cita, el impacto va a venir vacío"
    return data.get("message") or "encontrado"


def openai_tools(mcp_tools: list[Any], simplify: bool) -> list[dict[str, Any]]:
    """Tools MCP → formato de function calling OpenAI (sección 4.2)."""
    converted = []
    for tool in mcp_tools:
        schema = tool.input_schema or {"type": "object", "properties": {}}
        if simplify:
            schema = _strip_nulls(schema)
        converted.append(
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description or "",
                    "parameters": schema,
                },
            }
        )
    return converted


def _strip_nulls(node: Any) -> Any:
    """Quita `null` de los anyOf de los opcionales: hay modelos que no aceptan anyOf/null."""
    if isinstance(node, list):
        return [_strip_nulls(item) for item in node]
    if not isinstance(node, dict):
        return node
    node = {key: _strip_nulls(value) for key, value in node.items()}
    variants = node.get("anyOf")
    if isinstance(variants, list):
        kept = [v for v in variants if not (isinstance(v, dict) and v.get("type") == "null")]
        if len(kept) == 1:
            node.pop("anyOf")
            node = {**kept[0], **node}
        else:
            node["anyOf"] = kept
        if node.get("default") is None:
            node.pop("default", None)
    return node


@dataclass
class ToolRun:
    name: str
    arguments: dict[str, Any] | None
    ok: bool
    status: str | None  # found / ambiguous / not_found (si la tool lo informa)
    detail: str  # mensaje de la tool o del error
    seconds: float


async def run_tool(client: Client, name: str, raw_arguments: str) -> tuple[ToolRun, str]:
    """Ejecuta una tool pedida por el modelo; devuelve el registro y el texto para el modelo."""
    started = time.monotonic()
    try:
        arguments = json.loads(raw_arguments or "{}")
        if not isinstance(arguments, dict):
            raise ValueError("los argumentos no son un objeto JSON")
    except ValueError as exc:
        message = f"ERROR: argumentos inválidos para {name}: {exc}"
        return ToolRun(name, None, False, None, message, 0.0), message
    if name not in EXPECTED_TOOLS:
        message = f"ERROR: la herramienta {name} no existe"
        return ToolRun(name, arguments, False, None, message, 0.0), message

    result = await client.call_tool(name, arguments)
    seconds = time.monotonic() - started
    if result.is_error:
        message = f"ERROR: {_error_text(result)}"
        return ToolRun(name, arguments, False, None, message, seconds), message
    data = result.structured_content or {}
    run = ToolRun(name, arguments, True, data.get("status"), data.get("message") or "", seconds)
    return run, _for_model(data)


def _error_text(result: Any) -> str:
    return result.content[0].text if result.content else "sin detalle"


def _for_model(data: dict[str, Any]) -> str:
    """JSON del resultado; si es muy grande, el resumen y las primeras relaciones."""
    text = json.dumps(data, ensure_ascii=False, default=str)
    if len(text) <= MAX_TOOL_RESULT_CHARS:
        return text
    trimmed = dict(data)
    for key in ("relations", "direct", "indirect", "candidates"):
        if isinstance(trimmed.get(key), list):
            trimmed[key] = trimmed[key][:10]
    trimmed["nota"] = "Resultado recortado: se muestran los primeros 10 de cada lista."
    return json.dumps(trimmed, ensure_ascii=False, default=str)[:MAX_TOOL_RESULT_CHARS]


# ----------------------------------------------------------------------------- LLM


def build_llm(cfg: Config) -> AsyncOpenAI:
    """Cliente OpenAI-compatible: directo o por VLLM_PROXY, con la verificación SSL configurada."""
    # openai 3.x usa httpx2 (no httpx): el cliente propio tiene que ser httpx2.AsyncClient.
    http_client = httpx2.AsyncClient(
        trust_env=False,
        proxy=cfg.llm_proxy,
        verify=cfg.llm_verify,
        http1=True,
        http2=False,
    )
    # max_retries=0: el SDK reintenta 2 veces por defecto, y con un timeout de 120 s una
    # pregunta podía quedar 6 minutos sin respuesta ni aviso.
    return AsyncOpenAI(
        api_key=cfg.llm_api_key,
        base_url=cfg.llm_base_url,
        http_client=http_client,
        max_retries=0,
    )


def _get(obj: Any, key: str) -> Any:
    """Campo de un objeto del SDK o de un dict: LiteLLM a veces devuelve dicts."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


@dataclass
class ModelTurn:
    content: str
    tool_calls: list[dict[str, Any]]  # formato OpenAI, listo para el historial
    seconds: float = 0.0
    completion_tokens: int | None = None
    finish_reason: str | None = None


async def ask_model(
    llm: AsyncOpenAI,
    cfg: Config,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    label: str = "",
) -> ModelTurn:
    kwargs: dict[str, Any] = {
        "model": cfg.model,
        "messages": messages,
        "temperature": 0,
        "max_tokens": cfg.llm_max_tokens,
    }
    if tools:
        kwargs |= {"tools": tools, "tool_choice": "auto"}
    if cfg.llm_thinking is not None:
        # vLLM pasa chat_template_kwargs a la plantilla del modelo (Qwen3: enable_thinking).
        kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": cfg.llm_thinking}}
    started = time.monotonic()
    try:
        completion = await _with_heartbeat(
            llm.chat.completions.create(
                **kwargs, timeout=httpx2.Timeout(cfg.llm_timeout, connect=CONNECT_TIMEOUT)
            ),
            label,
        )
    except APITimeoutError as exc:
        if isinstance(exc.__cause__, httpx2.ConnectTimeout):
            raise ConfigError(_connect_hint(cfg, f"no conectó en {CONNECT_TIMEOUT:.0f} s")) from exc
        raise ConfigError(
            f"el LLM no respondió en {cfg.llm_timeout:.0f} s: subir VLLM_TIMEOUT o revisar la GPU"
        ) from exc
    except APIConnectionError as exc:
        raise ConfigError(_connect_hint(cfg, str(exc.__cause__ or exc))) from exc
    except APIStatusError as exc:
        raise ConfigError(_llm_status_hint(exc, cfg)) from exc
    choices = _get(completion, "choices") or []
    if not choices:
        raise RuntimeError("el LLM respondió sin choices")
    message = _get(choices[0], "message")
    finish_reason = _get(choices[0], "finish_reason")
    usage = _get(completion, "usage")
    calls = []
    for call in _get(message, "tool_calls") or []:
        function = _get(call, "function")
        calls.append(
            {
                "id": _get(call, "id") or f"call_{uuid.uuid4().hex[:12]}",
                "type": "function",
                "function": {
                    "name": _get(function, "name") or "",
                    "arguments": _get(function, "arguments") or "{}",
                },
            }
        )
    content = _THINK.sub("", _get(message, "content") or "").strip()
    if finish_reason == "length" and not calls and not content:
        raise RuntimeError(
            f"el LLM agotó VLLM_MAX_TOKENS={cfg.llm_max_tokens} sin responder (probablemente "
            "razonando): VLLM_ENABLE_THINKING=false o subir VLLM_MAX_TOKENS"
        )
    return ModelTurn(
        content=content,
        tool_calls=calls,
        seconds=time.monotonic() - started,
        completion_tokens=_get(usage, "completion_tokens"),
        finish_reason=finish_reason,
    )


# Sin --reasoning-parser en vLLM, el razonamiento de Qwen3 llega dentro del texto.
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


async def _with_heartbeat(awaitable: Any, label: str) -> Any:
    """Espera la respuesta del LLM avisando cada HEARTBEAT_SECONDS que sigue esperando."""
    task = asyncio.ensure_future(awaitable)
    waited = 0
    while True:
        done, _ = await asyncio.wait({task}, timeout=HEARTBEAT_SECONDS)
        if done:
            return task.result()
        waited += HEARTBEAT_SECONDS
        print(f"      … {label} esperando al LLM: {waited} s", flush=True)


def _connect_hint(cfg: Config, detail: str) -> str:
    """Qué revisar cuando no se puede abrir la conexión con el LLM."""
    if cfg.llm_proxy:
        route = (
            f"por el proxy {cfg.llm_proxy}: revisar VLLM_PROXY y que el proxy permita ese destino"
        )
    else:
        route = (
            "directo, sin proxy: si este servidor solo sale por el proxy, indicarlo en VLLM_PROXY "
            "(ver docs/prueba-mcp-llm.md)"
        )
    return (
        f"no se pudo conectar con el LLM en {cfg.llm_base_url} ({detail}). Se intentó {route}. "
        "Revisar también VLLM_BASE_URL y VLLM_VERIFY_SSL"
    )


def _llm_status_hint(exc: APIStatusError, cfg: Config) -> str:
    """Mensaje claro para los errores HTTP del LLM más comunes."""
    detail = str(exc.message)[:400]
    if exc.status_code in (401, 403):
        return f"el LLM rechazó la clave ({exc.status_code}): revisar VLLM_API_KEY. {detail}"
    if exc.status_code == 404:
        return (
            f"el LLM no encuentra el modelo o la ruta (404): revisar MODEL_NAME={cfg.model} y "
            f"que VLLM_BASE_URL termine en /v1. {detail}"
        )
    if exc.status_code == 400 and "tool" in detail.lower():
        return (
            "el LLM no acepta tools (400). En vLLM hay que arrancarlo con "
            "--enable-auto-tool-choice --tool-call-parser <parser del modelo>; si el problema son "
            f"los esquemas, probar --simplify-schemas. {detail}"
        )
    return f"el LLM respondió {exc.status_code}: {detail}"


@dataclass
class Conversation:
    answer: str = ""
    tool_runs: list[ToolRun] = field(default_factory=list)
    llm_turns: list[ModelTurn] = field(default_factory=list)
    finished: bool = False
    seconds: float = 0.0


async def converse(
    llm: AsyncOpenAI,
    cfg: Config,
    mcp: Client,
    tools: list[dict[str, Any]],
    question: str,
    max_steps: int,
    label: str = "",
) -> Conversation:
    """Bucle de tool calling con tope de pasos (docs/integracion-chatbot-mcp.md, sección 4.2)."""
    started = time.monotonic()
    result = Conversation()
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]
    for step in range(1, max_steps + 1):
        turn = await ask_model(llm, cfg, messages, tools, f"{label} paso {step}")
        result.llm_turns.append(turn)
        if not turn.tool_calls:
            result.answer, result.finished = turn.content, True
            break
        messages.append(
            {"role": "assistant", "content": turn.content or None, "tool_calls": turn.tool_calls}
        )
        # Si pide varias tools a la vez, se ejecutan todas antes de volver al modelo.
        for call in turn.tool_calls:
            run, content = await run_tool(
                mcp, call["function"]["name"], call["function"]["arguments"]
            )
            result.tool_runs.append(run)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
    result.seconds = time.monotonic() - started
    return result


# ----------------------------------------------------------------------------- casos de prueba


@dataclass(frozen=True)
class Case:
    key: str
    question: str
    tool: str | None  # None: no debe llamar a ninguna tool
    arguments: dict[str, str] = field(default_factory=dict)  # deben venir con este valor
    statuses: tuple[str, ...] = ()  # status aceptados en la respuesta de la tool
    answer_hint: str | None = None  # palabra que conviene que aparezca (solo aviso)


def build_cases(code: str | None, norma: str | None) -> list[Case]:
    cases = [
        Case(
            "estado",
            "¿Qué tan actualizados están los datos de relaciones entre documentos?",
            "get_iso_trace_status",
        ),
        Case("sin-tools", "¿Qué modelo y versión sos?", None),
        Case(
            "inexistente",
            f"¿Quién cita al {UNKNOWN_CODE}?",
            "get_document_citers",
            {"code": UNKNOWN_CODE},
            ("not_found",),
        ),
    ]
    if code:
        target = f"{code} de la norma {norma}" if norma else code
        expected = {"code": code} | ({"norma": norma} if norma else {})
        statuses = ("found",) if norma else ("found", "ambiguous")
        cases += [
            Case(
                "citadores", f"¿Quién cita al {target}?", "get_document_citers", expected, statuses
            ),
            Case(
                "citas",
                f"¿Qué documentos cita el {target}?",
                "get_document_citations",
                expected,
                statuses,
            ),
            Case(
                "impacto",
                f"Si modifico el {target}, ¿qué documentos debería revisar?",
                "get_citation_impact",
                expected,
                statuses,
                answer_hint="posible",
            ),
        ]
    return cases


def evaluate(case: Case, conv: Conversation) -> tuple[list[str], list[str]]:
    """Fallas (hacen fallar el caso) y avisos (no)."""
    failures: list[str] = []
    warnings: list[str] = []
    called = [run.name for run in conv.tool_runs]
    if not conv.finished:
        failures.append("se agotaron los pasos sin una respuesta final")
    elif not conv.answer:
        failures.append("la respuesta final vino vacía")

    if case.tool is None:
        if called:
            failures.append(f"no debía llamar tools y llamó a: {', '.join(called)}")
        return failures, warnings

    runs = [run for run in conv.tool_runs if run.name == case.tool]
    if not runs:
        failures.append(f"no llamó a {case.tool} (llamó a: {', '.join(called) or 'ninguna'})")
        return failures, warnings
    run = next((r for r in runs if _arguments_match(r.arguments, case.arguments)), None)
    if run is None:
        got = json.dumps(runs[0].arguments, ensure_ascii=False)
        want = json.dumps(case.arguments, ensure_ascii=False)
        failures.append(f"{case.tool} con argumentos {got}; se esperaba que incluyeran {want}")
        return failures, warnings
    if not run.ok:
        failures.append(f"{case.tool} devolvió error: {run.detail}")
    elif case.statuses and run.status not in case.statuses:
        failures.append(
            f"{case.tool} respondió status={run.status}; se esperaba {' o '.join(case.statuses)}"
            f" ({run.detail})"
        )
    if run.status == "ambiguous":
        warnings.append("el código existe en más de una norma: el modelo debería preguntar cuál")
    if case.answer_hint and case.answer_hint not in conv.answer.lower():
        warnings.append(f"la respuesta no dice «{case.answer_hint}»")
    return failures, warnings


def _arguments_match(actual: dict[str, Any] | None, expected: dict[str, str]) -> bool:
    if actual is None:
        return False
    return all(
        str(actual.get(key) or "").strip().casefold() == value.casefold()
        for key, value in expected.items()
    )


# ----------------------------------------------------------------------------- salida


def describe_runs(conv: Conversation) -> str:
    parts = []
    for run in conv.tool_runs:
        arguments = json.dumps(run.arguments, ensure_ascii=False) if run.arguments else ""
        state = run.status or ("ok" if run.ok else "error")
        parts.append(f"{run.name}({arguments}) → {state}")
    return " · ".join(parts) or "sin tools"


def print_details(conv: Conversation) -> None:
    for step, turn in enumerate(conv.llm_turns, start=1):
        tokens = f"{turn.completion_tokens} tokens" if turn.completion_tokens else "? tokens"
        print(
            f"      llm   paso {step}: {turn.seconds:.1f} s · {tokens} · "
            f"fin={turn.finish_reason} · {len(turn.tool_calls)} tool(s)"
        )
    for run in conv.tool_runs:
        arguments = json.dumps(run.arguments, ensure_ascii=False)
        print(f"      tool  {run.name}({arguments}) [{run.seconds:.1f} s]: {run.detail}")
    answer = conv.answer.replace("\n", "\n            ")
    print(f"      resp  {answer or '(vacía)'}")


async def run_suite(args: argparse.Namespace, cfg: Config) -> int:
    print("ISO Trace · prueba del MCP con el LLM local")
    thinking = {None: "lo que traiga el modelo", True: "sí", False: "no"}[cfg.llm_thinking]
    print(
        f"  LLM : {cfg.llm_base_url} · modelo {cfg.model} · timeout {cfg.llm_timeout:.0f} s · "
        f"max_tokens {cfg.llm_max_tokens} · thinking: {thinking} · "
        f"{'proxy ' + cfg.llm_proxy if cfg.llm_proxy else 'sin proxy'}"
    )
    async with AsyncExitStack() as stack:
        mcp = await connect_mcp(stack, cfg)
        mcp_tools, summary = await check_mcp(mcp)
        print(f"  MCP : {cfg.mcp_url} · {summary}")
        if args.code and not args.question:
            print(f"  Doc : {await check_document(mcp, args.code, args.norma)}")
        tools = openai_tools(mcp_tools, simplify=args.simplify_schemas)
        llm = build_llm(cfg)
        stack.push_async_callback(llm.close)

        if args.question:
            conv = await converse(llm, cfg, mcp, tools, args.question, args.max_steps, "pregunta")
            print(f"\nPregunta: {args.question}")
            print(f"Tools   : {describe_runs(conv)}  [{conv.seconds:.1f} s]")
            print(f"Respuesta:\n{conv.answer or '(sin respuesta final: se agotaron los pasos)'}")
            return 0 if conv.finished else 1

        cases = [
            c for c in build_cases(args.code, args.norma) if not args.case or c.key in args.case
        ]
        if not args.code:
            print("  (sin --code: solo se prueban estado, sin-tools e inexistente)")
        print()
        failed = 0
        for index, case in enumerate(cases, start=1):
            label = f"[{index}/{len(cases)}] {case.key}"
            try:
                conv = await converse(
                    llm, cfg, mcp, tools, case.question, args.max_steps, f"[{case.key}]"
                )
            except ConfigError:
                raise  # el LLM no está disponible: no tiene sentido seguir con los demás casos
            except Exception as exc:  # una falla puntual a mitad de la conversación
                failed += 1
                print(f"{label:<18} FALLA  {type(exc).__name__}: {exc}")
                continue
            failures, warnings = evaluate(case, conv)
            failed += bool(failures)
            verdict = "FALLA" if failures else "ok   "
            print(f"{label:<18} {verdict}  {describe_runs(conv)}  [{conv.seconds:.1f} s]")
            for message in failures:
                print(f"      ✗ {message}")
            for message in warnings:
                print(f"      ! {message}")
            if args.verbose or failures:
                print(f"      preg  {case.question}")
                print_details(conv)
        print(f"\nResultado: {len(cases) - failed}/{len(cases)} ok")
        return 1 if failed else 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prueba de punta a punta: LLM local + tools MCP de ISO Trace.",
    )
    parser.add_argument(
        "--env-file",
        action="append",
        type=Path,
        default=[],
        help="archivo .env con la configuración (se puede repetir)",
    )
    parser.add_argument("--code", help="documento real a consultar, por ejemplo PR-SGS-410")
    parser.add_argument("--norma", help="norma del documento, por ejemplo 'SGSI ISO 27001'")
    parser.add_argument("--question", help="hacer solo esta pregunta y mostrar la conversación")
    parser.add_argument(
        "--case",
        action="append",
        help="correr solo este caso (estado, sin-tools, inexistente, citadores, "
        "citas, impacto); se puede repetir",
    )
    parser.add_argument("--max-steps", type=int, default=6, help="tope de pasos por pregunta")
    parser.add_argument(
        "--simplify-schemas",
        action="store_true",
        help="quitar null/anyOf de los esquemas, para modelos que no los aceptan",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="mostrar las tools llamadas y la respuesta de cada caso",
    )
    return parser.parse_args(argv)


def _leaf_errors(exc: BaseException) -> list[BaseException]:
    """Las excepciones reales dentro de los ExceptionGroup del cliente MCP (anyio)."""
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for inner in exc.exceptions for leaf in _leaf_errors(inner)]
    return [exc]


def main(argv: list[str] | None = None) -> int:
    # Una consola sin UTF-8 no debe cortar la prueba por un carácter (→, ✗, ·).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parse_args(argv)
    try:
        cfg = load_config(args.env_file)
        disable_proxies()
        return asyncio.run(run_suite(args, cfg))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        for error in _leaf_errors(exc):
            if isinstance(error, ConfigError):
                print(f"\nError: {error}", file=sys.stderr)
            else:
                print(f"\nError inesperado: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
