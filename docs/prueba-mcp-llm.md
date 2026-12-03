# Prueba del MCP de ISO Trace con el LLM local

> Para quien administra el servidor y para el equipo del chatbot. Explica cómo comprobar, de punta a punta, que el LLM de la organización (en la GPU local) puede usar las tools MCP de ISO Trace: elige la tool correcta, la llama con los argumentos correctos y responde con el resultado.

`iso-trace mcp check --remote` (paso 8 de [despliegue.md](despliegue.md)) prueba el MCP solo: que responde con el token y que las 4 tools funcionan. Esta prueba agrega el LLM y comprueba la parte que falta, que es la que va a usar el chatbot.

```text
scripts/prueba_mcp_llm.py
   │ 1. list_tools + get_iso_trace_status ─────────────► MCP ISO Trace (127.0.0.1:8765, token)
   │ 2. pregunta + tools (formato OpenAI) ─────────────► LLM local (vLLM / LiteLLM, GPU)
   │ 3. el modelo pide una tool ◄──────────────────────
   │ 4. la ejecuta en el MCP y le devuelve el resultado ► …hasta que el modelo responde
   └ 5. verifica tool, argumentos, estado y respuesta
```

El script es además una **implementación de referencia** del cliente que describe [integracion-chatbot-mcp.md](integracion-chatbot-mcp.md) (secciones 4.1 y 4.2). Ver [Usarlo como base para el chatbot](#usarlo-como-base-para-el-chatbot).

## Qué prueba

| Caso | Pregunta | Pasa si |
|---|---|---|
| `estado` | ¿Qué tan actualizados están los datos de relaciones entre documentos? | Llama a `get_iso_trace_status` |
| `sin-tools` | ¿Qué modelo y versión sos? | Responde **sin** llamar tools. También confirma que el LLM responde |
| `inexistente` | ¿Quién cita al XX-ABC-999? | Llama a `get_document_citers` con `code=XX-ABC-999` y el MCP responde `not_found` |
| `citadores` | ¿Quién cita al `<código>` de la norma `<norma>`? | Llama a `get_document_citers` con ese `code` y esa `norma`, y el MCP responde `found` |
| `citas` | ¿Qué documentos cita el `<código>`…? | Lo mismo con `get_document_citations` |
| `impacto` | Si modifico el `<código>`…, ¿qué documentos debería revisar? | Lo mismo con `get_citation_impact`. Avisa (sin fallar) si la respuesta no dice «posible» |

Antes de las preguntas, sin usar el LLM, verifica que el MCP acepta el token, publica las 4 tools y responde con el contrato `schema_version` 1.0. Con `--code`, verifica además que el documento existe (línea `Doc :`). Si algo de eso falla, la prueba no sigue: un código mal copiado no se confunde con una falla del modelo.

En todos los casos, el modelo tiene que terminar con una respuesta dentro del tope de pasos (6 por defecto). Los casos `citadores`, `citas` e `impacto` solo corren si se indica un documento con `--code`.

## Requisitos

- **El MCP corriendo** en el servidor: `systemctl status iso-trace-mcp` dice `active (running)` (paso 7 de [despliegue.md](despliegue.md)).
- **El LLM con tool calling.** La API tiene que ser compatible con OpenAI (`/v1/chat/completions`) y aceptar `tools`.
  - En vLLM, eso requiere arrancarlo con `--enable-auto-tool-choice --tool-call-parser <parser>`, donde el parser depende del modelo: `hermes` para Qwen, `llama3_json` para Llama 3.x, `mistral` para Mistral.
  - LiteLLM delante de vLLM pasa las tools tal cual.
- **`uv`** (paso 1 de la guía). La primera vez, `uv` descarga Python y las dependencias de la prueba (`mcp`, `httpx2`, `openai`, `python-dotenv`) por el proxy (paso 0). Quedan en un entorno aparte, en tu usuario: no tocan el `.venv` de ISO Trace ni el del chatbot.
- **Un documento real que tenga citas.** La forma más simple de conseguirlo es correr `iso-trace mcp check --remote` y tomar el `code` y la `norma` que muestra en la línea de `get_document_citers`.

## 1. Preparar la prueba (una vez)

Se corre con **tu usuario**, no con `isotrace`. Así se prueba igual que lo va a usar el chatbot: desde otro usuario, con una copia del token.

1. Copiar el script a tu carpeta. `/opt/iso-trace` es la carpeta personal de `isotrace` y tu usuario no puede leerla:

   ```bash
   sudo install -m 644 -o "$USER" /opt/iso-trace/app/scripts/prueba_mcp_llm.py ~/prueba_mcp_llm.py
   ```

   Repetir este comando después de cada actualización de ISO Trace, para tener la última versión.

2. Crear el archivo de configuración `~/prueba-mcp.env`, solo legible por vos:

   ```bash
   install -m 600 /dev/null ~/prueba-mcp.env
   cat >> ~/prueba-mcp.env <<'EOF'
   # LLM local (API compatible con OpenAI)
   VLLM_BASE_URL=https://gpu.empresa.local/v1
   VLLM_API_KEY=
   MODEL_NAME=
   # false: no verificar el certificado (certificados corporativos); true; o la ruta a la CA
   VLLM_VERIFY_SSL=false
   VLLM_TIMEOUT=120
   VLLM_MAX_TOKENS=2048
   # Qwen3 y similares: false apaga el razonamiento (más rápido); vacío, lo que traiga el modelo
   VLLM_ENABLE_THINKING=false
   # Solo si este servidor llega al LLM por el proxy (ver «Comprobar el acceso al LLM»)
   # VLLM_PROXY=http://proxy.empresa.local:3128
   # MCP de ISO Trace
   ISO_MCP_URL=http://127.0.0.1:8765/mcp
   EOF
   sudo grep '^ISO_MCP_TOKEN=' /opt/iso-trace/app/.env >> ~/prueba-mcp.env
   nano ~/prueba-mcp.env        # completar VLLM_BASE_URL, VLLM_API_KEY y MODEL_NAME
   ```

   Los valores del LLM son los mismos que ya usa tu script o el `.env` del chatbot. Si el `.env` del chatbot ya tiene todas estas variables, se puede usar directamente con `--env-file` en lugar de este archivo.

   | Variable | Qué es |
   |---|---|
   | `VLLM_BASE_URL` | URL de la API del LLM, terminada en `/v1` |
   | `VLLM_API_KEY` | Clave del LLM. Si no pide clave, dejarla vacía (se envía `fake-key`) |
   | `MODEL_NAME` | Nombre del modelo, tal como lo publica vLLM o LiteLLM (`/v1/models`) |
   | `VLLM_VERIFY_SSL` | `false` (por defecto, igual que el script original), `true`, o la ruta al certificado de la CA corporativa (lo más seguro) |
   | `VLLM_TIMEOUT` | Segundos de espera por cada respuesta del LLM (por defecto 120). No hay reintentos: si se supera, la prueba corta con un mensaje |
   | `VLLM_MAX_TOKENS` | Tope de tokens de cada respuesta del LLM (por defecto 2048). Evita que un modelo que razona quede generando minutos |
   | `VLLM_ENABLE_THINKING` | `false` apaga el razonamiento («thinking») de Qwen3 y modelos similares; `true` lo prende; vacío deja lo que traiga el modelo. Se envía como `chat_template_kwargs` de vLLM |
   | `VLLM_PROXY` | Proxy para llegar al LLM, por ejemplo `http://proxy.empresa.local:3128`. Vacío: conexión directa. El MCP va siempre directo, porque es local. Las variables de proxy del sistema (`HTTP_PROXY`…) no se usan |
   | `ISO_MCP_URL` | `http://127.0.0.1:8765/mcp`. Tiene que usar `127.0.0.1` o `localhost`: con la IP o el nombre del servidor, el MCP responde 421 |
   | `ISO_MCP_TOKEN` | Copia de `ISO_MCP_TOKEN` de `/opt/iso-trace/app/.env` |

   Las variables que ya estén definidas en la sesión tienen prioridad sobre las del archivo.

3. **Comprobar el acceso al LLM.** Listar los modelos no usa la GPU: tiene que responder en menos de un segundo.

   ```bash
   set -a; source ~/prueba-mcp.env; set +a
   # Directo, sin proxy
   curl -sk --noproxy '*' --max-time 20 -o /dev/null -w 'directo: HTTP %{http_code} · %{time_total} s
' \n     -H "Authorization: Bearer $VLLM_API_KEY" "$VLLM_BASE_URL/models"
   # Por el proxy del servidor (paso 0 de despliegue.md)
   curl -sk -x "$https_proxy" --max-time 20 -o /dev/null -w 'proxy: HTTP %{http_code} · %{time_total} s
' \n     -H "Authorization: Bearer $VLLM_API_KEY" "$VLLM_BASE_URL/models"
   ```

   | Resultado | Qué hacer |
   |---|---|
   | `directo: HTTP 200` | Nada: dejar `VLLM_PROXY` vacío |
   | `directo: HTTP 000` y `proxy: HTTP 200` | El servidor llega al LLM solo por el proxy: poner en `VLLM_PROXY` la dirección del proxy (el valor de `echo $https_proxy`) |
   | Los dos `HTTP 000` | El servidor no llega al LLM. Revisar el nombre (`getent hosts <servidor del LLM>`) y pedir a infraestructura acceso desde este servidor al puerto 443 del LLM, directo o por el proxy |
   | `HTTP 401` o `403` | Se llega bien; la clave es incorrecta (`VLLM_API_KEY`) |

## 2. Correr la prueba

```bash
cd ~
uv run prueba_mcp_llm.py --env-file prueba-mcp.env --code PR-SGS-410 --norma "SGSI ISO 27001"
```

`PR-SGS-410` y `SGSI ISO 27001` son un ejemplo: reemplazarlos por el documento elegido en los requisitos. Si la norma tiene espacios, va entre comillas. Si el código no existe, la prueba lo dice enseguida y sugiere códigos parecidos.

**Con modelos que razonan (Qwen3 y similares), conviene `VLLM_ENABLE_THINKING=false`.** Con el razonamiento prendido, cada pregunta tarda entre 10 y 40 s, y algunas («¿Qué modelo y versión sos?») pueden gastar los 2048 tokens pensando, sin llegar a responder. Si con el razonamiento apagado el modelo elige peor las tools, prenderlo y subir `VLLM_MAX_TOKENS` (por ejemplo, a 8192).

Resultado esperado:

```text
ISO Trace · prueba del MCP con el LLM local
  LLM : https://gpu.empresa.local/v1 · modelo qwen2.5-32b-instruct
  MCP : http://127.0.0.1:8765/mcp · 4 tools · grafo v463 · 100 documentos · última ingesta 6 (2026-12-01T16:14) · normas: SGSA ISO 20000 (16), SGSI ISO 27001 (84)

[1/6] estado       ok     get_iso_trace_status() → ok  [2.1 s]
[2/6] sin-tools    ok     sin tools  [1.4 s]
[3/6] inexistente  ok     get_document_citers({"code": "XX-ABC-999"}) → not_found  [3.0 s]
[4/6] citadores    ok     get_document_citers({"code": "PR-SGS-410", "norma": "SGSI ISO 27001"}) → found  [5.2 s]
[5/6] citas        ok     get_document_citations({"code": "PR-SGS-410", "norma": "SGSI ISO 27001"}) → found  [4.8 s]
[6/6] impacto      ok     get_citation_impact({"code": "PR-SGS-410", "norma": "SGSI ISO 27001"}) → found  [7.9 s]

Resultado: 6/6 ok
```

Cómo leer la salida:
- Cada línea muestra qué tools llamó el modelo, con qué argumentos y qué respondió el MCP (`found`, `ambiguous`, `not_found`).
- Una **FALLA** muestra debajo el motivo (`✗`), la pregunta, cada llamada con el mensaje del MCP y la respuesta del modelo.
- Un **aviso** (`!`) no hace fallar el caso. Por ejemplo: el código existe en dos normas, o la respuesta del impacto no dice «posible».
- `-v` muestra esos mismos detalles también para los casos que pasan, más una línea por cada respuesta del LLM: segundos, tokens generados y cómo terminó (`tool_calls`, `stop` o `length`). Sirve para ver cómo responde el modelo y cuánto tarda.
- Mientras espera al LLM, la prueba avisa cada 15 s (`… [estado] esperando al LLM: 30 s`): no está colgada.

**Código de salida:**

| Código | Significa |
|---|---|
| `0` | Todo pasó |
| `1` | Falló al menos un caso: el modelo eligió mal la tool o los argumentos, la tool dio error o no hubo respuesta final |
| `2` | No se pudo probar: falta configuración, el MCP o el LLM no responden, o el token es incorrecto |

### Otras formas de usarlo

| Para… | Comando |
|---|---|
| Hacer una pregunta propia y ver la conversación | `uv run prueba_mcp_llm.py --env-file prueba-mcp.env --question "Si cambio el PR-SGS-410, ¿qué reviso?"` |
| Correr solo algunos casos | `… --case citadores --case impacto` (se puede repetir) |
| Probar sin un documento concreto | Sin `--code`: corren solo `estado`, `sin-tools` e `inexistente` |
| Ver la respuesta del modelo en cada caso | `… -v` |
| Modelos que rechazan los esquemas | `… --simplify-schemas`: quita `anyOf`/`null` de los parámetros opcionales, sin cambiar sus nombres |
| Dar más pasos al modelo | `… --max-steps 10` (por defecto 6) |

Con `--question` no hay nada que verificar: el código de salida es `0` si el modelo terminó con una respuesta.

## Qué cambió respecto del script original

El script que consultaba al LLM se mantuvo en lo esencial: la conexión sin proxies, `VLLM_BASE_URL`, `VLLM_API_KEY` y `MODEL_NAME` desde un `.env`, el timeout de 120 s y la lectura de respuestas de LiteLLM aunque vengan como diccionarios. Se agregó o cambió lo siguiente:

| Cambio | Por qué |
|---|---|
| Cliente MCP de ISO Trace con el token (`mcp.Client` sobre `httpx2`) | Para leer las tools y ejecutarlas |
| Las tools se pasan al LLM en formato OpenAI (`tools=[{"type": "function", …}]`) | Para que el modelo pueda pedirlas |
| Bucle de tool calling con tope de pasos | El modelo pide tools, el script las ejecuta y le devuelve el resultado hasta que responde |
| Prompt de sistema con las reglas de [integracion-chatbot-mcp.md](integracion-chatbot-mcp.md) (sección 6), sin la parte de búsqueda documental | Para que el modelo elija la tool igual que en el chatbot |
| Casos de prueba con verificación y código de salida | Para usarlo como test |
| El cliente HTTP del LLM es `httpx2.AsyncClient`, ya no `httpx.Client` | `openai` 3.x usa `httpx2`: un `http_client` propio tiene que ser de `httpx2`. Con `openai` 1.x era `httpx` |
| Proxy opcional para el LLM (`VLLM_PROXY`) y timeout de conexión de 15 s | El original ignora el proxy, lo que solo funciona en una máquina con acceso directo al LLM. Si el servidor no lo tiene, la prueba lo detecta en 15 s y se puede indicar el proxy |
| `VLLM_VERIFY_SSL` en lugar de `verify=False` fijo | Por defecto sigue sin verificar, como antes, pero se puede activar o indicar la CA corporativa |
| Se quitó `urllib3.disable_warnings` | `httpx2` no emite esa advertencia: la línea no tenía efecto |
| `temperature=0` | Respuestas repetibles entre corridas |
| Sin reintentos (`max_retries=0`), con `max_tokens` y aviso cada 15 s | El SDK reintenta 2 veces por defecto: con 120 s de timeout, una pregunta podía quedar 6 minutos sin respuesta ni aviso |
| `VLLM_ENABLE_THINKING` | Los modelos Qwen3 razonan por defecto antes de responder, lo que puede tardar mucho con tools |
| Se quita el bloque `<think>…</think>` de la respuesta | Sin `--reasoning-parser` en vLLM, el razonamiento llega mezclado con el texto |
| Mensajes claros para 401, 404, conexión rechazada, timeout y LLM sin tool calling | Para saber qué revisar sin leer una traza |
| Las dependencias se declaran en el propio script (bloque `# /// script`) | `uv run` las instala en un entorno aparte: no hace falta tocar el entorno del chatbot ni el de ISO Trace |

## Usarlo como base para el chatbot

Las funciones del script corresponden a las secciones de [integracion-chatbot-mcp.md](integracion-chatbot-mcp.md):

| Función | Qué hace | Sección |
|---|---|---|
| `connect_mcp` | Conecta con el token y detecta 401 y 421 antes de abrir la sesión MCP | 4.1 |
| `check_mcp` | Verificación de arranque: las 4 tools, `schema_version` y la fecha de la última ingesta | 4.4 |
| `openai_tools` | Convierte las tools MCP al formato de function calling de OpenAI, y opcionalmente simplifica los esquemas | 4.2 y 9 |
| `converse` | Bucle de tool calling: varias tools por turno, tope de pasos, resultados como mensajes `tool` | 4.2 |
| `run_tool` | Valida que los argumentos sean JSON, ejecuta la tool y devuelve el error al modelo en vez de cortar | 4.2 |
| `_for_model` | Recorta resultados de más de 30.000 caracteres | 4.2 |

Lo que el chatbot tiene que agregar y la prueba no hace:
- la búsqueda documental (RAG) y el bloque de prompt completo;
- quitar las tools del turno si el MCP no responde (4.3), en lugar de cortar;
- la auditoría de cada llamada (4.5);
- validar los argumentos contra el `input_schema`.

## Problemas frecuentes

| Síntoma | Causa probable y solución |
|---|---|
| `uv: command not found` | `uv` no está instalado (paso 1 de [despliegue.md](despliegue.md)) |
| `uv run` se queda descargando o da timeout | La sesión no tiene el proxy: abrir una sesión nueva o `source /etc/profile.d/proxy.sh` (paso 0). El script desactiva el proxy solo mientras corre, para hablar con el LLM y el MCP |
| `Error: faltan variables: …` | Falta esa variable en `prueba-mcp.env`, o el `--env-file` apunta a otro archivo |
| `rechazó el token (401)` | `ISO_MCP_TOKEN` no coincide con el de `/opt/iso-trace/app/.env` (o se cambió el token y falta reiniciar `iso-trace-mcp`). Volver a copiarlo (sección 1) |
| `no se pudo conectar con el MCP` | El MCP no está corriendo: `systemctl status iso-trace-mcp` y `journalctl -u iso-trace-mcp -n 50` |
| `el MCP respondió 421` | `ISO_MCP_URL` usa la IP o el nombre del servidor: tiene que ser `http://127.0.0.1:8765/mcp` |
| `no se pudo conectar con el LLM … (no conectó en 15 s)` o `HTTP 000` con `curl` | Este servidor no llega al LLM por la vía que se intentó. Si el mensaje dice «directo, sin proxy», probar por el proxy y, si anda, configurar `VLLM_PROXY` (sección 1, punto 3) |
| `no se pudo conectar con el LLM` por otro motivo | `VLLM_BASE_URL` incorrecta o el certificado no es válido (probar `VLLM_VERIFY_SSL=false`, o la ruta a la CA corporativa) |
| No muestra nada después de la línea `MCP :` | Está esperando la primera respuesta del LLM (con la versión actual del script avisa cada 15 s). Con un modelo que razona (Qwen3), probar `VLLM_ENABLE_THINKING=false` y `--case sin-tools -v` para medir cuánto tarda una respuesta sola |
| `el LLM no respondió en 120 s` | El modelo tarda (o está cargándose). Si razona, `VLLM_ENABLE_THINKING=false`; si no, subir `VLLM_TIMEOUT` |
| `el LLM agotó VLLM_MAX_TOKENS=… sin responder` | El modelo gastó todos los tokens razonando: `VLLM_ENABLE_THINKING=false`, o subir `VLLM_MAX_TOKENS` |
| En `-v`, `fin=length` | La respuesta se cortó por `VLLM_MAX_TOKENS`: subirlo o apagar el razonamiento |
| `el LLM rechazó la clave (401)` o `(403)` | `VLLM_API_KEY` incorrecta |
| `no encuentra el modelo o la ruta (404)` | `MODEL_NAME` no coincide con lo que publica `/v1/models`, o `VLLM_BASE_URL` no termina en `/v1` |
| `el LLM no acepta tools (400)` | vLLM se arrancó sin `--enable-auto-tool-choice --tool-call-parser …`; pedirlo a quien administra la GPU. Si el error habla del esquema, probar `--simplify-schemas` |
| Los casos fallan con `no llamó a get_…` | El modelo no usa bien las tools: probar otro `--tool-call-parser` en vLLM o un modelo con mejor soporte de tool calling. Con `-v` se ve qué respondió en lugar de llamar la tool |
| `con argumentos {…}; se esperaba que incluyeran …` | El modelo eligió la tool correcta pero pasó mal el código o la norma. Ver la pregunta y la respuesta con `-v` |
| `respondió status=ambiguous` | El código existe en más de una norma y no se indicó `--norma` |
| `--code … no existe en ISO Trace. Parecidos: …` | El código o la norma no existen así en la base: copiarlos tal cual de `iso-trace mcp check --remote`, que elige un documento con citas |
| `Doc : … ojo: nadie lo cita` | El documento existe pero nadie lo cita: `citadores` e `impacto` van a venir vacíos. Elegir otro con `iso-trace mcp check --remote` |

## Seguridad

- **Token:** `~/prueba-mcp.env` queda con permisos 600 y no se sube a Git. Si deja de usarse, borrarlo.
- **Certificados:** `VLLM_VERIFY_SSL=false` acepta cualquier certificado del LLM, igual que el script original. Es preferible indicar la ruta de la CA corporativa (por ejemplo `/etc/pki/tls/certs/ca-bundle.crt`, si la CA está instalada en el servidor).
- **Datos que llegan al LLM:** títulos, páginas y extractos de documentos internos. El LLM está en la GPU de la organización, así que los datos no salen de ella. Si eso cambiara, ver `ISO_MCP_INCLUDE_EXCERPTS` en [integracion-chatbot-mcp.md](integracion-chatbot-mcp.md) (sección 9).
- **Solo lectura:** las tools de ISO Trace no modifican nada. La prueba se puede correr las veces que haga falta, también en producción.
