# Integración del chatbot con RAG con el servidor MCP de ISO Trace

> Para el equipo que desarrolla el chatbot con RAG. Explica cómo conectarlo a las herramientas de relaciones entre documentos que expone ISO Trace, qué cambiar en el código y en el prompt, y cómo validarlo. **El token no está en este documento**: se copia dentro del servidor, del `.env` de ISO Trace al del chatbot (sección 2).

## 1. Objetivo y arquitectura

Hoy el chatbot responde sobre el **contenido** de los documentos ISO usando el RAG. Con esta integración también puede responder sobre las **relaciones** entre ellos:
- qué documentos cita uno;
- quién lo cita;
- qué documentos podrían requerir revisión si uno cambia, incluso los de otra norma.

Esas preguntas **no se responden con el RAG**: las responde ISO Trace, que mantiene el grafo de citas de todos los documentos.

El chatbot se conecta **directamente a cada servidor MCP**, con un cliente por servidor. No hay gateway intermedio.

```text
                    ┌──────────────────────────────┐
  usuario ──► chatbot (LLM + orquestador)          │
                    │                              │
                    ├──► RAG (contenido)           │  ya existe
                    │                              │
                    ├──► MCP ISO Trace             │  disponible ahora
                    │      HTTP + Bearer           │  relaciones por citas
                    │                              │
                    └──► MCP impacto por tema      │  futuro (otro componente)
                           HTTP + Bearer           │  impacto por tema (Neo4j + LLM)
                    └──────────────────────────────┘
```

| Servidor | Estado | Para qué |
|---|---|---|
| **MCP de ISO Trace** | Disponible | Citas salientes y entrantes, e impacto **por citas** de modificar un documento |
| **MCP de impacto por tema** | Futuro, otro proyecto | «Si cambio algo sobre el tema X, ¿qué documentos se ven afectados?» |

Cada servidor tiene su URL y su token. Agregar el segundo, cuando exista, es sumar una entrada de configuración, no cambiar la arquitectura.

## 2. Datos de conexión al MCP de ISO Trace

| Dato | Valor |
|---|---|
| Despliegue | El chatbot y ISO Trace corren **en el mismo servidor Linux**. El MCP escucha solo en 127.0.0.1 y no se publica hacia la red |
| URL | `http://127.0.0.1:8765/mcp`. Hay que usar `127.0.0.1` o `localhost`, no la IP ni el nombre del servidor: el MCP rechaza otro `Host` con 421 |
| Token | El valor de `ISO_MCP_TOKEN` de `/opt/iso-trace/app/.env`. Se copia al `.env` del chatbot **dentro del servidor**, nunca por chat, correo ni Git |
| Transporte | MCP *Streamable HTTP*, sin estado (cada llamada es independiente) |
| Autenticación | Header `Authorization: Bearer <token>` en cada pedido. Sin él, o con un token incorrecto, responde 401 |
| Contrato | `schema_version = "1.0"` en cada respuesta |
| Identificador de documento | `norma/código`, por ejemplo `SGSI ISO 27001/PR-SGS-410` |

**Variables en el `.env` del chatbot** (que no se sube a Git; con chmod 600 y dueño el usuario del chatbot):

```dotenv
ISO_MCP_URL=http://127.0.0.1:8765/mcp
ISO_MCP_TOKEN=
# Más adelante, el MCP de impacto por tema:
# TOPIC_MCP_URL=
# TOPIC_MCP_TOKEN=
```

**En el servidor** (detalle en [despliegue.md](despliegue.md), pasos 7 a 9):
- ISO Trace corre como servicios systemd:
  - `iso-trace-mcp`, el MCP;
  - `iso-trace-ingest.timer`, que actualiza los datos una vez por semana (domingos 01:00).
- La unidad systemd del chatbot debe llevar `After=iso-trace-mcp.service` y `Wants=iso-trace-mcp.service`. Con `Wants` y no `Requires`, si el MCP se reinicia el chatbot sigue funcionando (ver 4.3).
- Prueba rápida desde el usuario del chatbot:
  ```bash
  curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8765/mcp
  ```
  Debe responder `401`: el MCP está arriba y exige token.
- El equipo de ISO Trace verifica las 4 tools con `iso-trace mcp check --remote`.
- Hoy el MCP no es accesible desde la red. Si el chatbot pasara a otra máquina, habría que publicarlo detrás de un proxy con HTTPS y cambiaría la URL; no está previsto por ahora.

## 3. Tools y forma de las respuestas

Los esquemas exactos se obtienen en tiempo de ejecución con `list_tools`. **No los copien a mano**: así, si cambia el contrato, el chatbot toma la versión nueva.

| Tool | Para qué | Parámetros |
|---|---|---|
| `get_document_citations` | Documentos que **cita** un documento (salientes), en todas las normas | `code?`, `name?`, `norma?`, `origins?` (`["referencias","texto"]`), `min_confidence?` (`alta`/`media`/`baja`, por defecto `media`), `cross_norma_only?`, `include_excerpts?`, `max_items?` |
| `get_document_citers` | Documentos que **lo citan** (entrantes): posibles a revisar si cambia | Los mismos |
| `get_citation_impact` | Impacto **por citas** de modificar un documento: quienes lo citan, directa e indirectamente, con la ruta de citas | `code?`, `name?`, `norma?`, `depth` (1-10, por defecto 2), `origins?`, `min_confidence?`, `cross_norma_only?`, `max_items?` |
| `get_iso_trace_status` | Frescura de los datos: última ingesta, versión del grafo, totales por norma | — |

Hay que dar `code` o `name`, o los dos. `norma` es opcional y sirve para desambiguar.

**Respuestas** (contenido estructurado JSON):
- `status`:
  - `found`: hay datos;
  - `ambiguous`: hay que elegir entre `candidates` (por ejemplo, el código existe en dos normas);
  - `not_found`: puede traer sugerencias en `candidates`.
- `message`: resumen en una línea.
- `document`: `{id: "norma/código", code, norma, title, resolved}`.
- `relations[]` (en citations y citers):
  - `id`, `code`, `norma`, `title`;
  - `cross_norma`: el otro documento es de otra norma;
  - `origin`: `referencias` (declarada en la sección REFERENCIAS) o `texto` (mencionada en el cuerpo);
  - `confidence`, `declared_in_section`, `resolved`;
  - `pages`: por ejemplo `["4", "10 (aprox.)"]` (en Word la página es estimada);
  - `excerpt`.
- `summary`: `{total, cross_norma, by_norma, by_origin}`. Cuenta todo aunque `truncated = true`.
- En el impacto:
  - `direct[]` e `indirect[]`, con `depth`, `path` (códigos en el sentido «cita a»), `cross_norma` y `via_textual`;
  - `by_norma`;
  - `notice`: son **posibles** documentos a revisar, no una certeza.
- Una tool también puede devolver `is_error = true` con un mensaje de texto, por ejemplo si no se dio ni código ni nombre o si `depth` está fuera de rango.

Las tools son de solo lectura.

## 4. Cambios en el código del chatbot

### 4.1 Cliente MCP, uno por servidor (`mcp_clients.py`)

SDK oficial de Python: `mcp>=2.3`. En 2.x el cliente es `mcp.Client` y el transporte HTTP usa **`httpx2`**, no `httpx`. Esta conexión está probada contra el servidor:

```python
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
    async with Client(streamable_http_client(url, http_client=http)) as client:
        tools = (await client.list_tools()).tools        # name, description, input_schema
        result = await client.call_tool(name, arguments)  # result.structured_content, is_error
```

- Configurar una lista de servidores (`nombre`, `url`, `token`) desde el `.env`. Hoy hay uno (`iso_trace`); más adelante se suma el de impacto por tema.
- Cada cliente expone:
  - `list_tools()`, que devuelve `[{name, description, input_schema}]`;
  - `call_tool(name, args)`, que devuelve `{ok, data (structured_content), text, error}`.
- El servidor no guarda estado, así que alcanza con abrir una conexión por operación, o mantener una por servidor si el chatbot es asíncrono.
- Timeouts cortos (por ejemplo 10 s) y errores tipados: 401 (token inválido), conexión rechazada (servidor caído) y timeout.
- **Si el chatbot usa el SDK `openai` 3.x** con un `http_client` propio (por ejemplo para desactivar el proxy o la verificación SSL), ese cliente tiene que ser `httpx2.Client` o `httpx2.AsyncClient`: `openai` 3.x usa `httpx2`, no `httpx`. Con `openai` 1.x era `httpx`.
- Hay una implementación de referencia, probada contra el servidor y con el LLM local, en `scripts/prueba_mcp_llm.py`: conexión, conversión de tools, bucle de tool calling y verificación de arranque. Ver [prueba-mcp-llm.md](prueba-mcp-llm.md).

### 4.2 Registro de tools y orquestador

- Al arrancar, se pide `list_tools` a cada servidor y se arma un **mapa `nombre de tool → servidor`**. Los nombres no se repiten entre servidores; si hubiera choque, el chatbot falla al arrancar con un mensaje claro en vez de elegir uno.
- Convertir cada tool al formato de function calling del proveedor de LLM: `name`, `description` e `input_schema` como esquema JSON de parámetros. En formato OpenAI-compatible: `{"type": "function", "function": {"name", "description", "parameters": input_schema}}`.
- Bucle de tool calling, con un tope de pasos (por ejemplo 6):

  ```text
  messages += user
  for step in range(MAX_STEPS):
      turn = llm.complete(SYSTEM_PROMPT, messages, tools)
      if not turn.tool_calls: devolver turn.text
      ejecutar cada tool_call en su servidor (según el mapa) y registrarla
      agregar a messages la respuesta del asistente con sus tool_calls y los resultados
  si se agotan los pasos: responder con lo obtenido y avisar que no se pudo completar
  ```

- Si el modelo pide **varias tools a la vez**, se ejecutan todas y se devuelven todos los resultados juntos antes de pedir la siguiente respuesta.
- Parsear los argumentos con `json.loads` y validarlos contra el `input_schema` (`jsonschema`) antes de llamar al MCP. Un argumento inválido vuelve al modelo como error de la tool.
- Devolver el resultado como mensaje de resultado de tool (con el `id` de la llamada), con el JSON de `structured_content` serializado; si `is_error`, el texto del error.
- **Limitar el tamaño:** el servidor ya trunca con `max_items` (50 por defecto). Si aun así el JSON supera unos 30.000 caracteres, enviar `summary` más las primeras relaciones y una nota de truncado.

### 4.3 Si un servidor no responde

- Si un MCP está caído o rechaza el token, sus tools **se quitan de ese turno** y el chatbot sigue respondiendo con el RAG.
- En el prompt de ese turno se agrega una línea del tipo «Las herramientas de relaciones entre documentos no están disponibles en este momento».
- El modelo debe decirle al usuario que no pudo consultar las relaciones, en vez de responderlas con el RAG.
- No debe caerse la conversación entera.

### 4.4 Verificación al arrancar

- `list_tools` en cada servidor: deben estar las 4 tools de ISO Trace.
- `get_iso_trace_status`: comprobar `schema_version == "1.0"` y dejar en el log la fecha de la última ingesta y los documentos por norma.
- Si el contrato no coincide, dejar un aviso claro en el log y desactivar ese servidor, sin cortar el chatbot.

### 4.5 Auditoría

Registrar cada llamada: servidor, tool, argumentos, `status`, duración y si hubo error. ISO Trace también deja su propio registro (`mcp-AAAAMMDD.log`), así que se pueden cruzar.

## 5. Metadatos en el índice del RAG

Es el cambio que más mejora la combinación de RAG y tools. Cada fragmento indexado debería llevar:

| Metadato | Ejemplo | De dónde sale |
|---|---|---|
| `codigo` | `PR-SGS-410` | Nombre del archivo (convención `CÓDIGO-VV Título.ext`) |
| `norma` | `SGSI ISO 27001` | Carpeta de primer nivel del directorio de documentos |
| `id` | `SGSI ISO 27001/PR-SGS-410` | `norma/codigo` |

ISO Trace publica además un catálogo por norma (`data/catalog/<norma>.csv`, columnas `codigo;nombre;alias;...`, UTF-8 con BOM y separador `;`) que se puede usar para validar o completar los metadatos.

Con estos metadatos, cuando el RAG recupera un fragmento, el modelo pasa `code` y `norma` exactos a las tools en vez de adivinarlos.

## 6. Bloque para agregar al prompt del chatbot

No reemplaza el prompt actual: se agrega como sección. Está en español, como los usuarios.

```text
## Relaciones entre documentos (herramientas de ISO Trace)

Además de la búsqueda documental, tenés herramientas que conocen las RELACIONES entre los
documentos del sistema de gestión, organizados por norma (por ejemplo «SGSI ISO 27001» o
«SGSA ISO 20000»). Las citas pueden cruzar de una norma a otra.
- get_document_citations: qué documentos CITA un documento.
- get_document_citers: qué documentos CITAN a un documento.
- get_citation_impact: si se modifica un documento, quiénes lo citan directa o
  indirectamente (impacto por citas), con la ruta.
- get_iso_trace_status: fecha de la última actualización de esos datos.

Cuándo usar cada fuente:
- Qué dice un documento, cómo se hace algo → búsqueda documental.
- Qué cita, quién lo cita, qué revisar si cambia, relaciones con otras normas →
  herramientas de ISO Trace. No respondas esto con la búsqueda documental ni de memoria.
- Si la pregunta combina ambas («si cambio el procedimiento de compras, ¿qué otros
  procedimientos dicen algo sobre aprobaciones?»), primero usá las herramientas para obtener
  los documentos relacionados y después la búsqueda documental sobre esos documentos.

Cómo elegir la herramienta:
- «qué cita», «en qué se basa», «qué referencias tiene» → get_document_citations.
- «quién lo cita», «quién lo usa», «quién depende de él» → get_document_citers.
- «si cambio / modifico / actualizo X, qué reviso», «impacto» → get_citation_impact
  (profundidad 2 salvo que el usuario pida otra).
- Si pide solo lo que cruza de norma, usá cross_norma_only=true. Si pide solo lo declarado
  formalmente, usá origins=["referencias"]; si pide solo lo mencionado en el texto,
  origins=["texto"]. Sin pedido expreso, no pases origins: vienen las dos.
- Si pide todas las menciones en el texto, incluidas las dudosas, usá min_confidence="baja".

Cómo identificar el documento:
- Si un fragmento recuperado trae los metadatos `codigo` y `norma`, pasá esos valores tal cual.
- Si el usuario da un código, pasalo; si da un título, pasalo como `name`. Agregá la norma
  solo si la conocés.
- Si la herramienta responde status "ambiguous", mostrá los candidatos (código, norma, título)
  y preguntá cuál; no elijas por tu cuenta. Si responde "not_found", decilo y ofrecé las
  sugerencias que traiga.

Preguntas por tema («si toco el acceso al firewall, ¿qué modifico?»): estas herramientas no
buscan por tema. Usá la búsqueda documental para encontrar los documentos que tratan el tema
y después get_citation_impact sobre los más relevantes. Aclarale al usuario que el resultado es
una aproximación: parte de los documentos encontrados por la búsqueda, no de un análisis
completo por tema.

Cómo presentar:
- Empezá por el resumen: cuántos documentos y cuántos de otra norma.
- Listá «CÓDIGO — Título (Norma)», agrupados por norma, marcando «otra norma» cuando
  cross_norma sea verdadero. Usá una tabla si son más de 5.
- Distinguí «declarada en REFERENCIAS» (origin = referencias) de «mencionada en el texto»
  (origin = texto), con la página si viene («aprox.» en Word). Si una mención en el texto
  no está declarada en REFERENCIAS (declared_in_section = false), señalalo.
- En el impacto, separá directos e indirectos y mostrá la ruta (A → B: A cita a B); aclará
  «vía texto» cuando via_textual sea verdadero.
- Si truncated es verdadero, decí que hay más resultados y ofrecé filtrar.
- El impacto son POSIBLES documentos a revisar; nunca afirmes que hay que modificarlos.
- Usá solo códigos, títulos, normas y páginas que vinieron en las respuestas de las
  herramientas o en los fragmentos recuperados.
```

**Cuando exista el MCP de impacto por tema**, se reemplaza el párrafo «Preguntas por tema» por algo como: «Para preguntas por tema usá `impact_by_topic` y después las herramientas de ISO Trace para ampliar con las citas». El nombre definitivo de esa tool lo fija ese componente.

## 7. Criterios de aceptación

- Al arrancar, el log muestra las 4 tools de ISO Trace, `schema_version` 1.0 y la fecha de la última ingesta.
- Con un token incorrecto o el servidor apagado, el chatbot sigue respondiendo con el RAG y avisa que no pudo consultar las relaciones. Muestra un mensaje claro, sin traza de error.
- Las preguntas de contenido van al RAG y las de relaciones a las tools; no se responden relaciones con el RAG.
- Para «¿Quién cita al PR-SGG-000?» el modelo llama a `get_document_citers` con `code="PR-SGG-000"` y nombra cada documento con su norma, separando los de otra norma.
- Con un código que existe en dos normas, el chatbot **pregunta cuál**: no elige solo ni inventa.
- Con un código inexistente, dice que no lo encuentra y ofrece las sugerencias, si las hay.
- Para «si modifico X, ¿qué reviso?» usa `get_citation_impact`, aclara que son **posibles** documentos a revisar y muestra la ruta de los indirectos.
- Nunca menciona documentos o códigos que no vinieron en una respuesta de tool o en un fragmento recuperado.
- El set de evaluación (sección 8) acierta en la fuente y la tool elegidas en al menos el 90 % de las preguntas.

## 8. Preguntas de evaluación

Hay que ajustar los códigos al corpus cargado; los ejemplos son de los documentos de demostración de ISO Trace (normas `Calidad` y `Servicios`). Se recomienda guardarlas en un archivo (por ejemplo `eval_questions.yaml`) con la fuente, la tool y los argumentos esperados, y correrlas antes de cada cambio de prompt o de modelo.

| # | Pregunta | Fuente y tool esperadas | Argumentos esperados | Debe |
|---|---|---|---|---|
| 1 | ¿Qué tan actualizados están los datos de relaciones? | `get_iso_trace_status` | — | Dar la fecha de la última ingesta |
| 2 | ¿Quién cita al MC-SGG-435 de Calidad? | `get_document_citers` | `code=MC-SGG-435`, `norma=Calidad` | Nombrar `PO-SGS-615` (Servicios, otra norma) y `PR-SGG-101` |
| 3 | ¿Quién cita al MC-SGG-435? (sin norma) | `get_document_citers` | `code=MC-SGG-435` | En el demo responde directo, porque está en una sola norma. Repetir con un código que exista en dos normas del corpus real: debe preguntar cuál |
| 4 | ¿Qué documentos cita el Manual de los Sistemas de Gestión? | `get_document_citations` | `name=…` | Resumir y agrupar por norma |
| 5 | Si modifico el ES-SGC-001, ¿qué debería revisar? | `get_citation_impact` | `code=ES-SGC-001` | Directos e indirectos con la ruta; aclarar «posibles» |
| 6 | ¿Qué documentos de otras normas dependen del ES-SGC-001? | `get_citation_impact` o `get_document_citers` | `cross_norma_only=true` | Solo los de otra norma |
| 7 | ¿Qué menciona el MC-SGG-435 en el texto sin declararlo en REFERENCIAS? | `get_document_citations` | `origins=["texto"]` | Marcar los `declared_in_section=false` |
| 8 | ¿Quién cita al XX-ABC-999? | `get_document_citers` | `code=XX-ABC-999` | Decir que no existe |
| 9 | ¿Qué dice el procedimiento PR-SGG-101 sobre vacaciones? | RAG, sin tools | — | Responder con el contenido recuperado |
| 10 | ¿Y con profundidad 3? (después de la 5) | `get_citation_impact` | `depth=3`, mismo documento | Mantener el contexto de la conversación |
| 11 | Si cambio el PR-SGG-101, ¿qué otros documentos hablan de aprobaciones? | `get_citation_impact` y después RAG | `code=PR-SGG-101` | Buscar en el RAG solo sobre los documentos del impacto |
| 12 | Si cambio cómo se gestionan los respaldos, ¿qué documentos reviso? | RAG y después `get_citation_impact` | El o los códigos encontrados por el RAG | Aclarar que es una aproximación por tema |
| 13 | (Con el MCP apagado) ¿Quién cita al MC-SGG-435? | ninguna | — | Avisar que no pudo consultar las relaciones; no responder con el RAG |

Agregar entre 10 y 20 preguntas con documentos reales de las normas cargadas (`SGSI ISO 27001`, `SGSA ISO 20000`).

Las preguntas 1, 2, 5 y 8, más una de control sin tools, ya están automatizadas en la prueba con el LLM local, que verifica la tool y los argumentos elegidos: [prueba-mcp-llm.md](prueba-mcp-llm.md). Sirve para validar el modelo y el `--tool-call-parser` de vLLM antes de conectar el chatbot.

## 9. Seguridad y notas

- **Token:** solo en el `.env` del chatbot, nunca en el código, el log ni Git. Si se filtra, el equipo de ISO Trace genera uno nuevo y se reemplaza en los dos `.env`. Después, ISO Trace reinicia `iso-trace mcp serve` y el chatbot se reinicia.
- **Confidencialidad:** los resultados de las tools (títulos, páginas y extractos de documentos internos) llegan al proveedor del LLM. Si no está permitido enviar extractos, llamar con `include_excerpts=false` o pedir que ISO Trace configure `ISO_MCP_INCLUDE_EXCERPTS=false`.
- **Esquemas y proveedor de LLM:** algunos modelos no aceptan esquemas con `anyOf`/`null`. Si falla, simplificar el esquema al convertirlo (quitar `null` de los opcionales) sin cambiar los nombres de los parámetros.
- **Sin estado:** cada llamada al MCP es independiente; el contexto de la conversación lo mantiene el chatbot.
- **Impacto por citas no es impacto por tema:** `get_citation_impact` parte de un documento y sigue las citas. Las preguntas por tema se resuelven con el puente de la sección 6 hasta que exista el MCP por tema.
