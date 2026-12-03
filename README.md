# ISO Trace — Trazabilidad documental ISO

ISO Trace procesa los documentos del sistema de gestión de calidad ISO (PDF, Word y planillas Excel), identifica las referencias que cada documento declara en su sección **REFERENCIAS** y las que menciona en el cuerpo del texto (**referencias textuales**), y construye un grafo dirigido de relaciones. Con ese grafo responde una pregunta concreta: **si modifico este documento, ¿qué otros documentos podrían necesitar revisión?**

> **Estado: MVP completo (fases 1 a 7 del [plan de implementación](docs/IMPLEMENTATION_PLAN.md)).** Funcionan la CLI (base, extracción, ingesta incremental con log por corrida, grafo único organizado por norma, impacto, exportación, validación y set de referencia), la API REST de consulta y la interfaz web. Además: catálogo de documentos por norma, editable a mano; referencias textuales (menciones en el cuerpo, por código o por nombre) con su página, distinguidas en la interfaz; un **servidor MCP** con 4 tools para que un chatbot consulte las relaciones entre documentos, y el **despliegue en un servidor Linux** con systemd. La dockerización está prevista ([Dockerización (futura)](#dockerización-futura)). Queda pendiente anotar el set de referencia sobre los documentos reales para medir precisión y recall (ver [docs/operations.md](docs/operations.md)).

---

## Características (MVP)

- **Ingesta desde la CLI**, completa o incremental (por hash SHA-256), idempotente y transaccional por documento.
- **Dos orígenes de referencias**, siempre distinguidos:
  - **Sección REFERENCIAS**: los códigos declarados en esa sección (como hasta ahora).
  - **Referencias textuales**: menciones a otro documento en cualquier párrafo del cuerpo, por su código, por su nombre del catálogo, por un alias o por un nombre parecido (por ejemplo, «al modificar esta sección también se debería modificar el Procedimiento de Compras»). Se guardan con la página donde aparecen y una confianza (alta, media o baja).
- **Catálogo de documentos por norma**: un CSV por norma (código, nombre, alias, fecha de último procesamiento, estado), editable a mano o regenerado con `iso-trace obtener-catalogo`. Es la base de la búsqueda de referencias textuales.
- **Normas externas y secciones citadas**: «ISO 9001:2015, cláusula 7.5.3» se registra como cita a una norma externa, y «punto 5.2 del PR-SGG-000» guarda la sección citada.
- **Validación contra la lista maestra** (por ejemplo `LC-SGSA-915`): documentos que faltan en el corpus, que no figuran en la lista o con nombre distinto.
- **Subgrupos** como `Procedimientos`, independientes del tipo de documento (un `PR-` puede estar en el grupo general).
- **Evidencia** de cada referencia: página, párrafo, tabla y extracto.
- **Referencias pendientes**: si se cita un documento todavía no incorporado, el código se conserva y se resuelve cuando ese documento se ingesta.
- **Grafo dirigido único** con NetworkX, organizado por norma: referencias salientes y entrantes (también entre normas), dependencias transitivas, ciclos y documentos aislados.
- **Planillas Excel** (`.xlsx`, `.xlsm`, `.xls`) como documentos que se pueden citar (no se analizan sus referencias).
- **Log de cada ingesta**: un archivo por corrida con documentos procesados, referencias, duplicados, incidencias y errores.
- **Análisis de impacto** con profundidad configurable y la ruta que explica por qué aparece cada documento.
- **Exportación** del grafo a GraphML y JSON, y a CSV (para Excel) del impacto, de la lista de documentos relacionados con un documento (lo que cita y quién lo cita) y de las referencias textuales.
- **Panel de calidad**: secciones ambiguas, códigos inválidos, duplicados, autorreferencias, PDF que requieren OCR, títulos citados inconsistentes, documentos **mencionados en el texto pero no declarados en REFERENCIAS**, diferencias con la lista maestra y más.
- **Servidor MCP de solo lectura** para chatbots: `get_document_citations`, `get_document_citers`, `get_citation_impact` y `get_iso_trace_status`, por HTTP con token o por stdio.
- **Despliegue en Linux** (CentOS Stream 9) con systemd: servidor MCP permanente, ingesta incremental y reintento semanales, respaldo diario; opcionalmente, la interfaz web publicada con nginx por HTTPS ([docs/despliegue.md](docs/despliegue.md)).
- **Interfaz web de consulta** con búsqueda por norma, detalle (con recuadros separados para la sección REFERENCIAS y para las menciones en el texto), **documento a modificar** (lo que cita y, opcionalmente, quién lo cita, en lista y resaltado sobre el grafo completo), impacto y grafo interactivo. Las referencias textuales se ven en naranja y punteadas, y un interruptor las excluye.

---

## Conceptos clave

### Dirección de las relaciones

Una arista `A → B` significa **A cita a B**.

| Pregunta | Se responde con |
|---|---|
| ¿Qué documentos usa A? | Referencias **salientes** de A |
| ¿Qué documentos dependen de B? | Referencias **entrantes** de B |
| Si cambia B, ¿qué podría requerir revisión? | **Impacto**: entrantes de B, de forma directa (profundidad 1) o transitiva (profundidad 2 o más) |

```mermaid
flowchart LR
    C -->|cita| A -->|cita| B["B (modificado)"]
```

Si cambia **B**, el impacto incluye **A** (directo) y **C** (indirecto, ruta `C → A → B`).

> El impacto es un listado de **posibles documentos a revisar**, no la confirmación de que deban modificarse.

### Un solo grafo, organizado por norma

Todos los documentos forman **un único grafo**, porque hay referencias cruzadas entre normas. Cada carpeta de primer nivel del directorio de documentos es una **norma**, que organiza y filtra los documentos:

```text
data/documents/
  ISO 9001/    -> norma "ISO 9001"
  ISO 14001/   -> norma "ISO 14001"
```

- El código es único dentro de cada norma: el mismo código en dos normas son dos documentos distintos.
- Una cita se resuelve primero en la norma de quien cita; si allí no existe, en la única otra norma que tenga ese código. Si lo tienen varias otras normas, la cita queda pendiente y se informa como ambigua (`ambiguous_reference`).
- El impacto y las dependencias cruzan normas.
- Los archivos sueltos en la raíz no pertenecen a ninguna norma: se informan y no se procesan.
- Las planillas (`.xlsx`, `.xlsm`, `.xls`) se identifican por el nombre del archivo y quedan como documentos que se pueden citar.
- Si el mismo archivo está copiado en varias normas, se informa (`duplicate_across_normas`) para mantener las copias sincronizadas.

### Varias ediciones del mismo documento

Si un código aparece en varios archivos de la misma norma, se publica la edición vigente: la de mayor versión, siempre que ninguna versión menor sea más reciente. Las copias idénticas y las ediciones anteriores quedan como avisos informativos. Si versión y fecha no coinciden (por ejemplo, informes anuales cuya versión se reinicia), no se publica ninguna y se registra `ambiguous_editions` para decidir a mano.

### Relación lógica y ocurrencias

Si un documento cita el mismo código dos veces, se guarda **una** relación y **dos** evidencias. Los duplicados no crean aristas múltiples.

### Referencias textuales (menciones en el cuerpo)

Además de la sección REFERENCIAS, ISO Trace busca en el **cuerpo** de cada PDF y DOCX (todo lo que está fuera de esa sección, sin encabezados ni pies de página, índice ni cuadros de texto) las menciones a otros documentos:

| Cómo se reconoce | Ejemplo | Confianza |
|---|---|---|
| Código, con o sin corchetes | «ver [PR-SGG-200]», «según PR-SGG-200» | alta |
| Código y nombre juntos | «PR-SGG-101 Procedimiento de Gestión del Personal» | alta |
| Nombre exacto del catálogo (sin importar tildes ni mayúsculas; puede ocupar dos líneas) | «se debería modificar el Procedimiento de Gestión del Personal» | media; **alta** con una frase disparadora |
| Alias del catálogo (las siglas respetan mayúsculas: `MC` no coincide con «mc») | «el MC define…» | media; alta con disparador |
| Nombre aproximado (títulos de 4 palabras o más, parecido ≥ 85 %) | «Procedimento de Compra de Insumo» | **baja**; media con disparador |

- **Frases disparadoras**: «ver», «según», «conforme a», «de acuerdo con», «establecido en», «modificar», «actualizar», «revisar»… en las 8 palabras anteriores a la mención, en la misma oración. Se configuran en `[textual]` del TOML.
- **Qué se guarda**: una relación por documento citado, con origen `textual`, y una evidencia por mención con página, encabezado bajo el que aparece, forma de la coincidencia, confianza, disparador, sección citada del destino («punto 5.2 del…») y extracto.
- **Grafo e impacto**: entran las menciones de confianza media o alta. Si A cita a B en REFERENCIAS y además lo menciona en el texto, queda **una** arista con origen `both`. Las de confianza baja se muestran aparte como «posibles menciones».
- **Nombres repetidos**: si un nombre es de documentos de varias normas, se toma el de la norma del documento (como con los códigos). Si dos documentos de la misma norma tienen el mismo nombre, no se crea la relación y se informa `ambiguous_title_reference`.
- **Página en Word**: un `.docx` no guarda páginas; Word las calcula al mostrar o imprimir el archivo, según fuentes, márgenes e impresora. ISO Trace la **estima** con los saltos de página que Word deja guardados (`lastRenderedPageBreak`) y los saltos manuales, y la muestra como «pág. 10 (aprox.)». También guarda el párrafo exacto. En PDF la página es exacta.
- **Cuándo se busca**: al final de cada ingesta, después de regenerar el catálogo. Un documento se vuelve a escanear si cambió su archivo o el catálogo (nombres, alias, exclusiones). Si la sección REFERENCIAS es ambigua no se puede separar del cuerpo: se conservan las menciones anteriores y se informa `textual_scan_skipped`.
- **Incidencia `textual_not_declared`**: A menciona a B en el texto (confianza media o alta) pero no lo declara en su sección REFERENCIAS. Sirve para completar la sección.

### Catálogo por norma

Al terminar cada ingesta se escribe un CSV por norma en `ISO_CATALOG_DIR` (por defecto `data/catalog/<norma>.csv`, UTF-8 con BOM y `;`, se abre en Excel):

```text
codigo;nombre;alias;ultimo_procesamiento;estado
PR-SGG-000;Control de Documentos y Registros;CDR|Control documental;2026-11-30 14:02;activo
PR-SGG-101;Procedimiento de Gestión del Personal;;2026-11-30 14:02;activo
EX-TER-001;Norma corporativa externa;;;manual
```

- **`alias`**: nombres alternativos separados por `|`. Las siglas cortas se buscan como palabra completa y respetando mayúsculas.
- **`estado`**: `activo`, `baja` (el documento ya no está en el corpus: no se busca) o `manual` (fila agregada a mano: se busca aunque no haya documento y la cita queda pendiente).
- **Gana el archivo**: al regenerar se conservan el nombre, los alias y las filas manuales; se agregan los documentos nuevos y se actualizan la fecha y el estado. Si el nombre editado difiere del título del documento se informa en el log (`catalog_name_differs`).
- **`exclusiones.txt`** (misma carpeta): frases genéricas, una por línea, que no se buscan aunque sean el nombre o alias de un documento («Política», «Procedimiento»…).
- Los nombres de menos de 3 palabras y 15 caracteres no se buscan (dan falsos positivos); para ellos conviene un alias más largo o una sigla.
- Para aplicar una edición sin re-ingerir: `iso-trace escanear-textuales`. Para regenerar el catálogo sin buscar nada: `iso-trace obtener-catalogo`.

### Normas externas y secciones citadas

- Las citas a normas externas en el cuerpo (`ISO 9001:2015, cláusula 7.5.3`, `ISO/IEC 27001`, `NCh`, `UNE`) se guardan aparte, con año, cláusula, página y extracto. Si el nombre coincide con una norma del corpus (por ejemplo, la carpeta `ISO 9001`), se enlaza.
- `GET /api/standards?standard=ISO 9001&clause=7.5` responde qué documentos citan esa cláusula o sus subcláusulas: posibles documentos a revisar si cambia la norma.
- En una mención como «punto 5.2 del PR-SGG-000» o «PR-SGG-000, sección 5.2» se guarda la sección citada del destino (`→ §5.2`).

### Lista maestra

`iso-trace validar-lista-maestra --code LC-SGSA-915` lee la lista maestra (PDF, DOCX o XLSX) y la compara con el catálogo de su norma. Cada fila que empieza con un código es una entrada. Las diferencias quedan como incidencias:

- `master_list_missing_document`: la lista lo nombra y no está en el corpus.
- `master_list_unlisted_document`: está en el corpus y la lista no lo nombra.
- `master_list_title_mismatch`: el nombre no se parece al del catálogo (se tolera texto extra, como versión o fecha).

Con `ISO_MASTER_LISTS` la validación corre al final de cada ingesta.

### Estados de extracción

| Estado | Significado |
|---|---|
| `ok` | Sección REFERENCIAS encontrada, con códigos |
| `no_references` | Sección encontrada y vacía |
| `no_section` | El documento no tiene sección REFERENCIAS (listados, formularios). Se registra como nodo, sin incidencia |
| `needs_review` | Sección ambigua o límite incierto. Las referencias anteriores se conservan |
| `requires_ocr` | PDF sin texto seleccionable. Las referencias anteriores se conservan |
| `error` | Archivo corrupto, cifrado o ilegible. Las referencias anteriores se conservan |
| `source_code_unresolved` | No se pudo confirmar el código del documento |

Una extracción fallida **nunca** borra referencias vigentes.

---

## Documentos soportados

- **Formatos**:
  - `.pdf` con texto seleccionable y `.docx`: se analizan su sección REFERENCIAS y su cuerpo. Los PDF escaneados se detectan y se marcan como `requires_ocr` (el MVP no incluye OCR).
  - Planillas `.xlsx`, `.xlsm` y `.xls`: se identifican por el nombre del archivo (o la propiedad `Referencia` en XLSX/XLSM) y quedan como documentos que se pueden citar, con estado `not_applicable`. No se analiza su contenido.
  - Cualquier otra extensión se omite.
  - Si un código tiene varios archivos en la misma norma, se prefiere PDF > DOCX > XLSX > XLSM > XLS (ver [Varias ediciones](#varias-ediciones-del-mismo-documento)).
- **Código del documento**: se toma del nombre de archivo con la convención `CODE-VV Título.ext` (por ejemplo `PO-SGSA-918-02 Política de Gestión de Cambios.pdf`) y se confirma con la portada (`Referencia/Versión : CODE/VV`), el encabezado de página o las propiedades del Word. Si las fuentes se contradicen, no se publica nada y se registra una incidencia.
- **Formato de las referencias**: códigos entre corchetes, como `[ES-SGC-001]`, con el patrón `[A-Z]{2,4}-[A-Z0-9]{2,5}-\d{3,5}`.

Ejemplo de sección:

```text
4 REFERENCIAS
[PO-SGS-400]   Política de Seguridad de la Información
[ES-SGC-001]   Política de la Calidad
Procedimientos
[PR-SGG-000]   Control de Documentos y Registros
[PR-SGG-101]   Procedimiento de Gestión del Personal
5 HISTORIAL
```

---

## Arquitectura

```mermaid
flowchart LR
    F[(PDF / DOCX / Excel)] --> CLI[CLI Typer]
    CLI --> X[Extractor<br/>PyMuPDF · python-docx · openpyxl]
    X --> S[Sincronización<br/>por documento]
    S --> DB[(SQLite)]
    DB --> G[Grafo NetworkX<br/>e impacto]
    G --> API[FastAPI<br/>solo lectura]
    API --> UI[React · MUI<br/>Cytoscape.js]
    G --> MCP[Servidor MCP<br/>4 tools, solo lectura]
    MCP --> BOT[Chatbot con RAG<br/>otro proyecto]
    S --> CAT[[Catálogo CSV<br/>por norma]]
    CAT --> S
```

| Componente | Qué hace | Cómo se usa |
|---|---|---|
| **CLI** (`iso-trace`) | Ingesta, catálogo, validación, consultas, exportación y administración | Terminal; en el servidor, también la ejecutan los timers de systemd |
| **Base SQLite** | Única fuente de verdad: documentos, referencias, evidencias, incidencias, corridas | La escribe solo la ingesta; la API y el MCP la leen |
| **API REST** (FastAPI) | Consultas para la interfaz web | `iso-trace api serve` |
| **Interfaz web** (React) | Búsqueda, detalle, impacto, grafo, documento a modificar, calidad | `npm run dev` en desarrollo; en el servidor, compilada y publicada con nginx (opcional) |
| **Servidor MCP** | Tools de solo lectura para un chatbot | `iso-trace mcp serve` (HTTP con token) o stdio |

| Área | Tecnología |
|---|---|
| Backend | Python ≥ 3.13, FastAPI, Pydantic v2, SQLAlchemy 2.x, Alembic, Typer |
| Base de datos | SQLite (fuente de verdad; `foreign_keys=ON`, WAL) |
| Procesamiento documental | PyMuPDF (PDF), python-docx (DOCX), openpyxl (XLSX/XLSM, solo identidad), expresiones regulares |
| Grafo | NetworkX (`DiGraph`) |
| Frontend | React, TypeScript, Vite, Material UI, Cytoscape.js, TanStack Query |
| MCP | SDK oficial de Python (`mcp` 2.x), Streamable HTTP con token Bearer |
| Calidad | pytest, Vitest, Ruff, oxlint |
| Despliegue | uv, systemd y, opcional, nginx (Linux); Docker previsto |

No se usan LLM, embeddings, RAG, LangChain ni Neo4j: el chatbot con RAG y el impacto por tema con Neo4j son otros proyectos que se conectan por MCP (ver [Arquitectura de la solución completa](#arquitectura-de-la-solución-completa)).

---

## Estructura del repositorio

```text
iso-trazabilidad/
  backend/
    app/
      api/          # FastAPI (routers, handlers)
      db/           # engine, sesión, pragmas
      ingestion/    # lectores PDF/DOCX, secciones, códigos, extractor, menciones textuales
      models/       # modelos SQLAlchemy
      schemas/      # esquemas Pydantic
      services/     # escaneo, sincronización, catálogo, escaneo textual, grafo, impacto, validación
      cli.py        # CLI iso-trace
      mcp_server.py # servidor MCP (tools de solo lectura para chatbots)
      config.py     # configuración por entorno
    migrations/     # Alembic
    tests/          # unit, integration, e2e, real
  frontend/
    src/{api,components,pages,graph,types}/
  deploy/           # plantillas para el servidor Linux: systemd, .env de producción, update.sh, backup.sh
  scripts/          # corpus de demostración y tarea programada de Windows
  docs/             # plan de implementación, documentación técnica, despliegue e integración del chatbot
  data/             # documentos, iso.db, logs y catálogo por norma (fuera de Git)
  samples/, golden/ # documentos reales y set de referencia para pruebas opcionales (fuera de Git)
  pyproject.toml, uv.lock
  .env.example
```

---

## Instalación

Requisitos: Python 3.13 o superior con [uv](https://docs.astral.sh/uv/), y Node.js LTS (20.19 o superior, por Vite 8) para la interfaz web.

```bash
# Backend
uv sync
cp .env.example .env
uv run iso-trace db init

# Frontend
cd frontend
npm ci
```

Esto es para desarrollo, en la PC. Para instalarlo en un **servidor Linux** (servidor MCP para el chatbot con RAG en el mismo servidor, ingesta y respaldo programados con systemd y, si hace falta, la interfaz web publicada con nginx), seguir [docs/despliegue.md](docs/despliegue.md). Para la dockerización prevista, ver [Dockerización (futura)](#dockerización-futura).

---

## Configuración

Variables de entorno (archivo `.env` en la raíz del repositorio). `.env` y las rutas relativas de estas variables se resuelven siempre **desde la raíz del repositorio**, así que `iso-trace` usa la misma base aunque se lance desde otra carpeta. Las rutas que se pasan como argumento a un comando (`iso-trace ingest data/documents`) sí son relativas a la carpeta actual; sin argumento, `ingest` usa `ISO_DOCUMENTS_DIR`.

| Variable | Por defecto | Descripción |
|---|---|---|
| `ISO_DATABASE_URL` | `sqlite:///data/iso.db` | Base de datos SQLite |
| `ISO_DOCUMENTS_DIR` | `data/documents` | Raíz de documentos; no se procesa nada fuera de ella |
| `ISO_MAX_DEPTH` | `10` | Profundidad máxima de impacto y grafo |
| `ISO_DEFAULT_DEPTH` | `2` | Profundidad por defecto |
| `ISO_GRAPH_MAX_NODES` | `300` | Tope de nodos por subgrafo |
| `ISO_GRAPH_FULL_MAX_NODES` | `3000` | Tope de nodos del grafo completo (vista "Documento a modificar") |
| `ISO_LOG_DIR` | `data/logs` | Carpeta de los logs de ingesta, un archivo por corrida |
| `ISO_LOG_LEVEL` | `INFO` | Nivel mínimo del log de ingesta |
| `ISO_LOG_KEEP` | `200` | Logs de ingesta a conservar; al terminar cada corrida se borran los más viejos (0 = sin límite) |
| `ISO_LOG_MAX_AGE_DAYS` | `0` | Antigüedad máxima de los logs en días (0 = sin límite) |
| `ISO_API_HOST` / `ISO_API_PORT` | `127.0.0.1` / `8000` | Dónde escucha la API (`iso-trace api serve`) |
| `ISO_API_URL` | `http://127.0.0.1:8000` | URL con que los clientes llegan a la API; la usa el proxy de Vite (lee el `.env` de la raíz). Vacía: se deriva de host y puerto |
| `ISO_WEB_URL` | `http://localhost:5173` | URL de la interfaz web. Vacía: el primer origen de `ISO_CORS_ORIGINS` |
| `ISO_CORS_ORIGINS` | `http://localhost:5173` | Orígenes permitidos para el frontend |
| `ISO_MCP_HOST` / `ISO_MCP_PORT` | `127.0.0.1` / `8765` | Dónde escucha `iso-trace mcp serve` en HTTP |
| `ISO_MCP_URL` | `http://127.0.0.1:8765/mcp` | URL con que el chatbot (y `iso-trace mcp check --remote`) llega al servidor MCP. Vacía: se deriva de host y puerto |
| `ISO_MCP_TOKEN` | — | Token Bearer exigido por el servidor MCP en HTTP |
| `ISO_MCP_MAX_ITEMS` | `50` | Máximo de documentos por respuesta de una tool (el resumen cuenta todos) |
| `ISO_MCP_INCLUDE_EXCERPTS` | `true` | Incluir extractos de evidencia en las respuestas MCP |
| `ISO_CATALOG_DIR` | `data/catalog` | Catálogo por norma (un CSV editable por norma) y `exclusiones.txt` |
| `ISO_MASTER_LISTS` | — | Listas maestras a validar al final de cada ingesta: `norma=CÓDIGO`, separadas por `;` (por ejemplo `SGSA ISO 20000=LC-SGSA-915`) |
| `ISO_EXTRACTION_CONFIG` | — | TOML opcional: alias de encabezados, terminadores y subgrupos (`[referencias]`) y búsqueda textual (`[textual]`) |
| `ISO_REAL_SAMPLES_DIR` | — | Documentos reales para las pruebas opcionales |
| `ISO_GOLDEN_SET` | — | CSV local con las referencias esperadas |

En el servidor Linux se usa [deploy/env.production.example](deploy/env.production.example), con rutas absolutas fuera del clon (`/var/lib/iso-trace`, `/srv/iso-trace/documents`).

Ejemplo de `[textual]` en el TOML de `ISO_EXTRACTION_CONFIG` (todos los valores son opcionales):

```toml
[textual]
trigger_phrases = ["ver", "según", "conforme a", "de acuerdo con", "modificar", "revisar"]
trigger_window = 8          # palabras antes de la mención donde se busca el disparador
min_name_words = 3          # un nombre más corto (y de menos de min_name_chars) no se busca
min_name_chars = 15
fuzzy_min_words = 4         # nombres aproximados: solo títulos de 4 palabras o más
fuzzy_threshold = 0.85
```

---

## Uso de la CLI

```bash
# Inicializar o migrar la base
iso-trace db init

# Ingesta completa del directorio (-v muestra en consola cada evento del log)
iso-trace ingest data/documents

# Solo documentos nuevos o modificados
iso-trace ingest data/documents --incremental

# Reprocesar un documento (siempre forzado); --code fija el código manualmente
iso-trace ingest-file "data/documents/PO-SGSA-918-02 Política de Gestión de Cambios.pdf"

# Ver qué extraería un archivo, sin tocar la base
iso-trace extract "data/documents/MC-SGG-435-23 Manual de los Sistemas de Gestión.pdf" --json

# Validar referencias e incidencias (--strict devuelve código de error si hay problemas)
iso-trace validate --format json

# Totales por norma
iso-trace graph list

# Análisis de impacto (--norma hace falta si el código es documento en más de una norma)
iso-trace impact ES-SGC-001 --depth 3
iso-trace impact MC-SGI-001 --norma "ISO 9001" --format csv --output impacto.csv

# Documentos relacionados (la lista de "Documento a modificar"): lo que cita y, con --citers,
# también quién lo cita. Formatos table, json o csv
iso-trace related MC-SGG-435 --norma "ISO 9001" --depth 2
iso-trace related MC-SGG-435 --norma "ISO 9001" --depth 2 --citers --format csv --output relacionados.csv

# Catálogo por norma: regenerarlo desde la base, sin ingerir (conserva las ediciones manuales)
iso-trace obtener-catalogo
iso-trace obtener-catalogo --norma "ISO 9001"

# Volver a buscar referencias textuales sin re-ingerir (después de editar el catálogo);
# --all re-escanea todos los documentos aunque no hayan cambiado
iso-trace escanear-textuales

# Referencias textuales en CSV para Excel (una fila por mención, con página y confianza)
iso-trace referencias-textuales --norma "ISO 9001" --min-confidence media --output textuales.csv

# Validar el catálogo de una norma contra su lista maestra (table, csv o json)
iso-trace validar-lista-maestra --code LC-SGSA-915
iso-trace validar-lista-maestra --file "data/documents/SGSA ISO 20000/LC-SGSA-915-02 Listado.pdf" --format csv -o lista.csv

# Servidor MCP para chatbots (ver "Servidor MCP"): HTTP con token, stdio y prueba de humo
iso-trace mcp serve
iso-trace mcp serve --transport stdio
iso-trace mcp check              # las 4 tools en el mismo proceso
iso-trace mcp check --remote     # las 4 tools por HTTP, con ISO_MCP_URL e ISO_MCP_TOKEN

# API REST para la interfaz web, y su esquema OpenAPI (lo usa npm run gen:api)
iso-trace api serve
iso-trace api openapi -o frontend/openapi.json

# Exportar el grafo completo a un solo archivo
iso-trace graph export --format graphml --output data/export/grafo.graphml

# Otras consultas
iso-trace issues list
iso-trace runs list
iso-trace runs show 12      # totales de la corrida y ruta de su log
iso-trace stats

# Purgar documentos cuyo archivo ya no existe
iso-trace prune --missing

# Set de referencia: borrador para anotar a mano y medición de precisión/recall
iso-trace golden draft samples --output golden/borrador.csv
iso-trace golden evaluate golden/expected.csv --samples samples
```

`iso-trace --help` y `iso-trace <comando> --help` muestran todas las opciones.

### Ingesta programada

| Dónde | Cómo |
|---|---|
| PC con Windows | `scripts/register-ingest-task.ps1` registra en el Programador de tareas la ingesta incremental y el reintento (`--retry-failed`) semanales. Detalle en [docs/operations.md](docs/operations.md) |
| Servidor Linux | Timers de systemd: ingesta y reintento los domingos y respaldo diario ([docs/despliegue.md](docs/despliegue.md)) |

El resultado de cada corrida se ve con `iso-trace runs list` y en el log de `ISO_LOG_DIR`.

---

## API REST

```bash
uv run iso-trace api serve        # 127.0.0.1:8000 (ISO_API_HOST / ISO_API_PORT)
```

La documentación interactiva queda en `http://127.0.0.1:8000/docs`.

| Endpoint | Descripción |
|---|---|
| `GET /api/normas` | Normas (carpetas raíz) con sus totales |
| `GET /api/documents?query=` | Búsqueda paginada por código o título, ordenada por norma y nombre (filtros: norma, tipo, sistema, carpeta, estado) |
| `GET /api/documents/{code}` | Detalle del documento |
| `GET /api/documents/{code}/references` | Referencias salientes, entrantes y no resueltas; cada una con su `origin` (`section` o `textual`), confianza y evidencia |
| `GET /api/documents/{code}/external-references` | Citas a normas externas (ISO 9001:2015 §7.5.3…) en el cuerpo del documento |
| `GET /api/documents/{code}/impact?depth=2` | Impacto directo e indirecto, con rutas |
| `GET /api/documents/{code}/impact.csv?depth=2` | Impacto en CSV |
| `GET /api/documents/{code}/dependencies?depth=2` | Dependencias salientes transitivas |
| `GET /api/documents/{code}/related.csv?depth=2&citers=true` | Documentos relacionados en CSV: lo que cita y, con `citers=true`, quién lo cita |
| `GET /api/graph?code=...&depth=2` | Subgrafo de vecindad para Cytoscape.js |
| `GET /api/graph/full` | Grafo completo (todas las normas) para resaltar lo que cita un documento |
| `GET /api/graph/cycles` | Ciclos detectados |
| `GET /api/references/unresolved` | Referencias a documentos no incorporados |
| `GET /api/references/textual.csv?norma=` | Referencias textuales en CSV para Excel |
| `GET /api/standards?standard=&clause=` | Documentos que citan una norma externa o una de sus cláusulas |
| `GET /api/quality/issues` | Incidencias de calidad |
| `GET /api/stats` | Estadísticas generales |
| `GET /api/ingestion/runs` | Historial de ingestas |

Los listados se paginan con `page` y `page_size`. Los errores siguen el formato `{"error": {"code", "message", "details"}}`.

Referencias, impacto, dependencias, sus CSV y el subgrafo aceptan `origins=section` u `origins=textual` (por defecto, los dos) y `min_confidence=alta|media|baja` para las textuales. Por defecto, el impacto y el grafo usan confianza media o alta, y las referencias de un documento devuelven también las de confianza baja.

Las rutas por documento aceptan `norma=`; es obligatorio si el código es documento en más de una norma (409 `norma_required`). Referencia completa: [docs/api.md](docs/api.md).

---

## Servidor MCP (tools para chatbots)

ISO Trace publica un servidor [MCP](https://modelcontextprotocol.io) de **solo lectura** para que un chatbot (por ejemplo, el del proyecto con RAG) consulte las relaciones entre documentos. El RAG responde sobre el **contenido**; estas tools, sobre las **relaciones**: qué cita un documento, quién lo cita y qué podría requerir revisión si cambia, también entre normas.

### Tools

| Tool | Para qué | Parámetros principales |
|---|---|---|
| `get_document_citations` | Documentos que **cita** el documento (salientes), en todas las normas | `code` y/o `name`, `norma`, `origins` (`referencias`, `texto`), `min_confidence`, `cross_norma_only`, `include_excerpts`, `max_items` |
| `get_document_citers` | Documentos que **lo citan** (entrantes): posibles documentos a revisar si cambia | Los mismos |
| `get_citation_impact` | Impacto **por citas** de modificarlo: quienes lo citan, directa o indirectamente, con la ruta de citas | `code` y/o `name`, `norma`, `depth` (1-10, por defecto 2), `origins`, `min_confidence`, `cross_norma_only`, `max_items` |
| `get_iso_trace_status` | Frescura de los datos: última ingesta, versión del grafo, totales por norma | — |

> El impacto **por tema** («si toco el acceso al firewall, ¿qué documentos modifico?») no está en este servidor: lo va a responder el MCP del componente de grafo de conocimiento (ver [Ideas y próximos pasos](#ideas-y-próximos-pasos)). `get_citation_impact` solo recorre las citas entre documentos.

- **Documento por código, por nombre o por ambos.** El nombre se compara con el título y con el nombre y los alias del catálogo: exacto, luego parcial, luego aproximado. Si el código está en varias normas, el nombre o `norma` desempatan.
- **Sin errores ante la ambigüedad:** la respuesta trae `status` = `found`, `ambiguous` (con `candidates`, para que el chatbot pregunte cuál) o `not_found` (con sugerencias).
- **Identificador común `norma/código`** (por ejemplo `SGSI ISO 27001/PR-SGS-410`): el mismo del grafo, de la web y del futuro componente de impacto por tema.
- **Cada relación** indica norma, `cross_norma`, `origin` (`referencias` = sección REFERENCIAS; `texto` = mención en el cuerpo), `confidence`, `declared_in_section`, `pages` (con «(aprox.)» en Word) y un extracto de hasta 200 caracteres.
- **Contrato versionado:** `schema_version` (hoy `1.0`) y salida estructurada (JSON con esquema) más el mismo JSON como texto.

Ejemplo (`get_document_citers` con `code="MC-SGG-435"`, `norma="Calidad"`, abreviado):

```json
{
  "schema_version": "1.0",
  "status": "found",
  "message": "Calidad/MC-SGG-435: 2 documento(s) lo citan (1 de otra norma); 2 relación(es) contando REFERENCIAS y texto por separado",
  "direction": "lo citan",
  "document": {"id": "Calidad/MC-SGG-435", "code": "MC-SGG-435", "norma": "Calidad", "title": "Manual de los Sistemas de Gestión", "resolved": true},
  "relations": [
    {"id": "Calidad/PR-SGG-101", "norma": "Calidad", "cross_norma": false, "origin": "referencias", "pages": []},
    {"id": "Servicios/PO-SGS-615", "norma": "Servicios", "cross_norma": true, "origin": "referencias", "pages": ["1"]}
  ],
  "summary": {"total": 2, "cross_norma": 1, "by_norma": {"Calidad": 1, "Servicios": 1}, "by_origin": {"referencias": 2}},
  "notice": "Relaciones extraídas de los documentos… posible documento a revisar…"
}
```

### Levantar el servidor

```powershell
# HTTP (para el chatbot): http://127.0.0.1:8765/mcp, exige token
$env:ISO_MCP_TOKEN = "un-token-largo-y-aleatorio"
uv run iso-trace mcp serve

# Otra interfaz o puerto (detrás de un proxy con TLS si sale del equipo)
uv run iso-trace mcp serve --host 0.0.0.0 --port 8765

# stdio (Claude Desktop, Claude Code o MCP Inspector lanzan el proceso)
uv run iso-trace mcp serve --transport stdio

# Prueba de humo: llama a las 4 tools contra la base, en el mismo proceso
uv run iso-trace mcp check
uv run iso-trace mcp check --code MC-SGG-435 --norma "SGSI ISO 27001"

# Comunicación real por HTTP: ISO_MCP_URL con ISO_MCP_TOKEN, con el servidor ya levantado
uv run iso-trace mcp check --remote
```

- **HTTP exige `ISO_MCP_TOKEN`:** el cliente envía `Authorization: Bearer <token>`; sin token o con otro responde 401. Solo para pruebas locales: `--insecure-local`, sin token y escuchando en 127.0.0.1.
- **Datos en vivo:** cada llamada abre una sesión de solo lectura sobre `iso.db`, así que una ingesta nueva se ve sin reiniciar el servidor. No necesita la API REST (`api serve`).
- **Auditoría:** cada llamada deja una línea en `ISO_LOG_DIR/mcp-AAAAMMDD.log` con la tool, los parámetros, el estado, la cantidad de resultados y la duración, nunca los extractos. Se depuran con `ISO_LOG_MAX_AGE_DAYS`.
- **Confidencialidad:** títulos y extractos llegan al proveedor del modelo del chatbot. Si no está permitido, `ISO_MCP_INCLUDE_EXCERPTS=false`.

### Probar las tools antes de integrar el chatbot

1. **`uv run iso-trace mcp check`**: las 4 tools deben responder `ok`. Con el servidor levantado, **`uv run iso-trace mcp check --remote`** hace lo mismo por HTTP, con la URL y el token del `.env`. Así prueba la misma comunicación que va a usar el chatbot: si el token no coincide informa «rechazó el token (401)», y si el servidor no responde, que no está corriendo.
2. **MCP Inspector con interfaz gráfica** (requiere Node.js):

   ```powershell
   npx @modelcontextprotocol/inspector
   ```

   En el navegador que se abre:
   - **stdio:** *Transport Type* `STDIO`, *Command* `uv`, *Arguments* `run iso-trace mcp serve --transport stdio`. Desde otra carpeta, agregar `--directory <ruta del repo>` antes de `iso-trace`.
   - **HTTP:** con `uv run iso-trace mcp serve` corriendo, *Transport Type* `Streamable HTTP`, URL `http://127.0.0.1:8765/mcp` y en *Authentication* el header `Authorization` con `Bearer <token>`.

   Después, *Tools → List Tools*, elegir una tool, completar los parámetros y *Run Tool*.
3. **MCP Inspector en modo CLI** (sirve para scripts). Los argumentos del servidor van después de `--`. Las variables de entorno se pasan con `-e`, porque el Inspector **no** hereda las de la terminal; sin `-e` usa el `.env` del repositorio.

   ```powershell
   npx @modelcontextprotocol/inspector --cli --method tools/list -- uv run iso-trace mcp serve --transport stdio
   npx @modelcontextprotocol/inspector --cli -e ISO_DATABASE_URL=sqlite:///data/demo/iso.db `
     --method tools/call --tool-name get_document_citers --tool-arg code=MC-SGG-435 --tool-arg norma=Calidad `
     -- uv run iso-trace mcp serve --transport stdio
   ```

4. **Con un asistente real**, para probar que el modelo elige bien la tool:
   - Claude Code: `claude mcp add --transport http iso-trace http://127.0.0.1:8765/mcp --header "Authorization: Bearer <token>"`.
   - Claude Desktop: en `claude_desktop_config.json`:

     ```json
     {"mcpServers": {"iso-trace": {"command": "uv", "args": ["run", "--directory", "C:\\ruta\\iso-trazabilidad", "iso-trace", "mcp", "serve", "--transport", "stdio"]}}}
     ```

### Integrarlo al chatbot (otro proyecto)

El chatbot con RAG corre en el **mismo servidor Linux** que ISO Trace y se conecta directo al MCP, sin gateway ni proxy:

1. **Conexión:** URL `http://127.0.0.1:8765/mcp` y header `Authorization: Bearer <ISO_MCP_TOKEN>`. El token se copia, dentro del servidor, del `.env` de ISO Trace al del chatbot. Con la IP o el nombre del servidor en la URL el MCP responde 421: tiene que ser `127.0.0.1` o `localhost`.
2. **Metadatos del RAG:** al indexar, guardar en cada fragmento el código y la norma (`norma/código`). El nombre del archivo (`CODE-VV Título.ext`), la primera carpeta y `data/catalog/<norma>.csv` los dan. Así el modelo pasa a la tool el código exacto de lo que recuperó.
3. **Prompt de sistema:** cuándo usar el RAG (contenido) y cuándo las tools (relaciones), qué hacer ante `ambiguous` y que el impacto son posibles documentos a revisar. El servidor también envía estas instrucciones al conectarse.
4. **Mismos documentos:** el RAG y la ingesta de ISO Trace deben leer la misma carpeta.

El documento para el equipo del chatbot, con el código de conexión, el bloque de prompt, los criterios de aceptación y las preguntas de evaluación, es [docs/integracion-chatbot-mcp.md](docs/integracion-chatbot-mcp.md). La instalación en el servidor está en [docs/despliegue.md](docs/despliegue.md), paso 9.

---

## Interfaz web

La interfaz web sirve para **buscar documentos y recorrer sus referencias**. Necesita dos procesos corriendo a la vez: la API (que lee la base SQLite) y el servidor del frontend (que la muestra en el navegador y le reenvía las llamadas a `/api`).

### 1. Antes de empezar

- Haber hecho la [instalación](#instalación) (`uv sync` en la raíz y `npm ci` en `frontend/`).
- Tener la base con documentos cargados. Si es la primera vez:

  ```bash
  uv run iso-trace db init
  uv run iso-trace ingest            # usa ISO_DOCUMENTS_DIR (por defecto data/documents)
  ```

  La ingesta debe informar `nuevos N`. Si el directorio no existe termina con error sin tocar la base, y si está vacío avisa que no encontró documentos. Cada norma es una carpeta dentro de `ISO_DOCUMENTS_DIR`: los archivos sueltos en la raíz no se procesan.

  La interfaz no ingesta documentos: para incorporar cambios se vuelve a correr `iso-trace ingest --incremental` y se recarga la página.

### 2. Levantar la API (terminal 1)

```bash
uv run iso-trace api serve         # http://127.0.0.1:8000
```

Para comprobar que responde, abrir `http://127.0.0.1:8000/api/health` (debe mostrar `"status":"ok"` y `"database":"ok"`). Dejar esta terminal abierta.

### 3. Levantar la interfaz (terminal 2)

```bash
cd frontend
npm run dev                        # http://127.0.0.1:5173
```

Abrir **http://127.0.0.1:5173** en el navegador. El servidor de Vite reenvía `/api` a `http://127.0.0.1:8000`; si la API corre en otro host o puerto, indicarlo antes de `npm run dev` con `ISO_API_URL` (en PowerShell: `$env:ISO_API_URL = "http://127.0.0.1:8001"`).

> La API muestra la base de `ISO_DATABASE_URL`. Si esa variable se define en la terminal, tiene prioridad sobre `.env` y vale solo para esa terminal: la ingesta y la API deben usar la misma.

**Versión compilada** (más rápida, sin recarga en caliente): con la API corriendo,

```bash
cd frontend
npm run build
npm run preview                    # http://127.0.0.1:4173, con el mismo reenvío de /api
```

### 4. Buscar y visualizar referencias

1. **Buscar**: escribir parte del código o del título (por ejemplo `SGC` o `Política`); los resultados se agrupan por norma y se pueden filtrar por norma, tipo y estado.
2. **Detalle**: al abrir un documento se ven sus metadatos y sus referencias en recuadros separados:
   - **Cita en REFERENCIAS** y **Lo citan en REFERENCIAS**: lo declarado en la sección, marcando los de otra norma, más los citados sin documento.
   - **Menciona en el texto** y **Lo mencionan en el texto** (borde naranja): las referencias textuales, con su confianza y la marca «no declarada en REFERENCIAS» cuando corresponde. Las de confianza baja quedan plegadas en «Posibles menciones».
   - **Normas externas citadas**: ISO 9001:2015 §7.5.3 y similares.
   - La evidencia de cada una muestra la página (exacta en PDF, «aprox.» en Word), la sección donde aparece, cómo se reconoció, el disparador y el extracto.
3. **Documento a modificar**: elegir el documento, ajustar la profundidad (1 = solo lo que cita directamente) y, si hace falta, activar "Mostrar también quién lo cita". La pestaña "Ver en el grafo" resalta esos documentos sobre el grafo completo. **Exportar CSV** descarga la misma lista que se ve en pantalla.
4. **Impacto**: quién cita al documento (posibles documentos a revisar) o qué cita, con la ruta de cada uno; también se exporta a CSV. Una ruta que pasa por una mención en el texto se marca «vía texto».
5. **Grafo**: vecindad interactiva; doble clic en un nodo para navegar a él. Las referencias textuales se dibujan **punteadas en naranja**; una relación declarada y además mencionada lleva la flecha naranja.
6. **Calidad**: incidencias (incluidas `textual_not_declared` y las de la lista maestra) y el botón **Exportar referencias textuales (CSV)**.

En Impacto y en Documento a modificar, el interruptor **Incluir referencias textuales** (activo por defecto) deja solo lo declarado en REFERENCIAS.

Cada vista guarda su estado en la URL (`?code=&norma=&depth=…`), así que se puede compartir con un enlace. Si un código es documento en más de una norma, la interfaz pide elegir cuál.

Los CSV se abren directamente en Excel (UTF-8 con BOM, separador `;`). El de documentos relacionados trae una columna `sentido` (`cita` o `lo cita`), la profundidad, si es directo o indirecto, si el código citado tiene documento (`resuelto`) y la ruta.

### Problemas frecuentes

| Síntoma | Causa probable |
|---|---|
| "Error 502 al consultar la API" en todas las vistas | La API no está corriendo, o corre en otro host/puerto que el indicado en `ISO_API_URL` |
| Vite muestra `http proxy error` con `ECONNREFUSED 127.0.0.1:8000` | Falta levantar la API (paso 2) |
| La búsqueda no devuelve nada | No se corrió `iso-trace ingest`, la ingesta no encontró documentos, o la API apunta a otra base: comparar `iso-trace graph list` con `/api/normas` y reiniciar la API si cambió la configuración |
| Vite avisa `Port 5173 is in use` y abre otro puerto | Otra instancia de `npm run dev` sigue abierta; usar la URL que muestra Vite o cerrar la anterior |
| El grafo completo no carga en "Documento a modificar" | Supera `ISO_GRAPH_FULL_MAX_NODES`; la lista y el CSV siguen disponibles |

Si cambia la API, `npm run gen:api` regenera los tipos TypeScript del frontend.

| Pantalla | Qué ofrece |
|---|---|
| **Buscar** | Documentos organizados por norma y nombre; búsqueda por código o título, filtros (norma, tipo, estado) y resultados paginados |
| **Documento a modificar** | Dado un documento: la lista de los documentos que cita (directos y, con más profundidad, indirectos, con su norma) y una pestaña que los muestra resaltados sobre el grafo completo, con cada norma como recuadro y el resto atenuado. El interruptor "Mostrar también quién lo cita" agrega, en lista y en azul sobre el grafo, los posibles documentos a revisar. "Exportar CSV" descarga la lista tal como se ve |
| **Detalle** | Metadatos, documentos que cita (marcando los de otra norma), documentos que lo citan, referencias no resueltas o ambiguas y su evidencia |
| **Impacto** | Profundidad ajustable, tabla de posibles documentos a revisar (o, en modo "Qué cita", de dependencias) con su ruta y exportación a CSV |
| **Grafo** | Subgrafo interactivo: nodo seleccionado resaltado, flechas hacia el documento citado, no resueltos diferenciados, zoom, filtros por tipo y relación, navegación con doble clic |
| **Calidad** | Totales por norma, incidencias (de la ingesta y calculadas) filtrables por tipo y severidad, referencias pendientes o ambiguas, ciclos e historial de ingestas con sus referencias y log |

La interfaz es de consulta: la ingesta y la actualización se hacen desde la CLI. Las vistas de grafo piden subgrafos; solo "Documento a modificar" carga el grafo completo, acotado por `ISO_GRAPH_FULL_MAX_NODES`.

---

## Pruebas y calidad

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest

# Opcional: pruebas con documentos reales (no versionados) y set de referencia anotado
ISO_REAL_SAMPLES_DIR=samples ISO_GOLDEN_SET=golden/expected.csv uv run pytest -m real_docs

# Opcional: rendimiento con 500 documentos sintéticos
uv run pytest -m benchmark -s

# Frontend
cd frontend
npm run lint
npm run typecheck
npm run test
npm run build
```

Las pruebas generan sus propios DOCX y PDF sintéticos, así que no hace falta ningún documento real. Incluyen una prueba de extremo a extremo (documentos → CLI → API, con reingesta incremental) y una que falla si `frontend/openapi.json` quedó desactualizado respecto de la API. Las pruebas `real_docs` se saltean si no se configuran `ISO_REAL_SAMPLES_DIR` o `ISO_GOLDEN_SET`.

---

## Pasada de prueba de los componentes

Una secuencia manual para recorrer todos los componentes (extractor, ingesta, grafo, API y web) sobre un corpus sintético, en una base aparte que no toca `data/iso.db`. Los comandos se ejecutan desde la raíz del repositorio, en este orden. Se muestran para PowerShell; en bash solo cambia el paso 0 (`export ISO_DATABASE_URL=...`).

**0. Entorno aislado** (vale para toda la sesión de la terminal; tiene prioridad sobre `.env`):

```powershell
$env:ISO_DATABASE_URL  = "sqlite:///data/demo/iso.db"
$env:ISO_DOCUMENTS_DIR = "data/demo/documents"
$env:ISO_LOG_DIR       = "data/demo/logs"
$env:ISO_CATALOG_DIR   = "data/demo/catalog"
```

**1. Pruebas automáticas y lint**: el punto de partida. Si algo falla aquí, no tiene sentido seguir.

```powershell
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

**2. Corpus de prueba**: dos normas (`Calidad`, `Servicios`) con PDF, DOCX y XLSX, más un PDF suelto en la raíz. Se regenera desde cero en cada ejecución.

```powershell
uv run python scripts/demo_corpus.py data/demo/documents
```

**3. Base, extracción e ingesta.**

```powershell
uv run iso-trace db init
uv run iso-trace extract "data/demo/documents/Calidad/MC-SGG-435-23 Manual.pdf"
uv run iso-trace ingest
uv run iso-trace ingest --incremental
uv run iso-trace ingest-file "data/demo/documents/Servicios/PO-SGS-615-01 Politica.pdf"
```

| Comando | Resultado esperado |
|---|---|
| `db init` | `Base migrada de vacía a 0006` |
| `extract` | Estado `ok`; 35 referencias únicas, 36 apariciones (`general` 27, `procedimientos` 8) |
| `ingest` | `nuevos 6`; 39 referencias, 1 duplicada, 31 pendientes; aviso por `suelto.pdf`; `catálogo: 2 norma(s)`; `referencias textuales: escaneados 5 · … referencias 6 · menciones 7`; ruta del log |
| `ingest --incremental` | `sin cambios 6` y `referencias textuales: escaneados 0 · sin cambios 5`: nada se reprocesa |
| `ingest-file` | `actualizados 1`: el reprocesamiento de un archivo siempre se fuerza |

**4. Grafo, impacto y consultas.**

```powershell
uv run iso-trace graph list
uv run iso-trace impact ES-SGC-001 --depth 3
uv run iso-trace graph export --format graphml --output data/demo/grafo.graphml
uv run iso-trace validate
uv run iso-trace issues list
uv run iso-trace runs list
uv run iso-trace runs show 1
uv run iso-trace stats
```

| Comando | Resultado esperado |
|---|---|
| `graph list` | `Calidad` 5 documentos, `Servicios` 1; 4 referencias a otra norma |
| `impact` | 2 directos (`MC-SGG-435`, `PO-SGS-615` de otra norma) y 1 indirecto (`PR-SGG-101 → MC-SGG-435 → ES-SGC-001`) |
| `graph export` | `39 nodos, 42 aristas` (incluye los códigos pendientes y las referencias textuales) |
| `validate` | 33 códigos pendientes (31 de REFERENCIAS más 2 que solo se mencionan en el texto), 2 ciclos informativos, avisos de títulos citados distintos (el corpus usa títulos genéricos) y 2 `textual_not_declared` (`MC-SGG-435` menciona `AC-AFP-698` y `ES-SGS-547` en la pág. 4) |
| `issues list` | Una incidencia `duplicate_in_section` (`PR-SGG-101` aparece 2 veces en el manual) |
| `runs list` / `runs show 1` | Tres corridas `completed` (full, incremental, single), con totales y ruta del log |

El log de cada corrida queda en `data/demo/logs/ingest-NNNNN-fecha.log`, con una línea `catalogo` por norma y una `textual` por documento.

**4b. Catálogo y referencias textuales.**

```powershell
Get-Content data/demo/catalog/Calidad.csv
uv run iso-trace referencias-textuales --norma Calidad
uv run iso-trace obtener-catalogo
uv run iso-trace escanear-textuales
uv run iso-trace escanear-textuales --all
```

| Comando | Resultado esperado |
|---|---|
| `Get-Content` | 5 filas (`ES-SGC-001`, `LC-SGC-500`, `MC-SGG-435`, `PR-SGG-101`, `RG-SGC-010`) con fecha y estado `activo` |
| `referencias-textuales` | 7 menciones: `MC-SGG-435` menciona en el cuerpo (págs. 3 y 4) `ES-SGG-547`, `ES-SGC-100`, `ES-SGG-597`, `AC-AFP-698` y `ES-SGS-547`; el listado `LC-SGC-500`, `PO-SGS-400` |
| `obtener-catalogo` | `Calidad` con 5 entradas y `Servicios` con 1, sin nuevos |
| `escanear-textuales` | `escaneados 0 · sin cambios 5`; con `--all`, `escaneados 5` |

Para probar la edición manual: agregar en `data/demo/catalog/Calidad.csv` un alias al manual (`MC-SGG-435;Manual de los Sistemas de Gestión;Manual SG;…`) y correr `uv run iso-trace escanear-textuales`. Se re-escanean los 5 documentos y el alias se conserva.

**5. API** (en la misma terminal, para que herede el entorno del paso 0):

```powershell
uv run iso-trace api serve
```

Desde otra terminal o el navegador, cada consulta debe responder 200:

```powershell
foreach ($u in "/api/normas", "/api/documents?query=SGC", "/api/documents/MC-SGG-435/references",
               "/api/documents/ES-SGC-001/impact?depth=3", "/api/graph?code=MC-SGG-435&depth=1",
               "/api/graph/full", "/api/quality/issues", "/api/stats",
               "/api/references/textual.csv", "/api/standards") {
  (Invoke-WebRequest "http://127.0.0.1:8000$u" -UseBasicParsing).StatusCode.ToString() + " $u"
}
```

La documentación interactiva queda en `http://127.0.0.1:8000/docs`.

**6. Frontend**: pruebas automáticas y luego recorrido manual con la API del paso 5 corriendo.

```powershell
cd frontend
npm run lint
npm run typecheck
npm run test
npm run build
npm run dev          # http://127.0.0.1:5173
```

En la interfaz, revisar:

- **Buscar**: los 6 documentos, agrupados en `Calidad` y `Servicios`.
- **Detalle** de `MC-SGG-435`: cita a `PO-SGS-615` (marcado como de otra norma); lo citan `PR-SGG-101` y `PO-SGS-615`; 31 referencias no resueltas. El recuadro naranja **Menciona en el texto** muestra las 5 menciones del cuerpo, con su página y «no declarada en REFERENCIAS» en `AC-AFP-698` y `ES-SGS-547`.
- **Impacto** de `ES-SGC-001` con profundidad 3: los mismos 3 documentos que en el paso 4.
- **Grafo** de `MC-SGG-435`: flechas del documento que cita hacia el citado; los no resueltos se ven diferenciados.
- **Documento a modificar** con `MC-SGG-435`: lo que cita aparece resaltado sobre el grafo completo, con una caja por norma; el interruptor "Mostrar también quién lo cita" agrega `PR-SGG-101` y `PO-SGS-615` en azul.
- **Calidad**: la incidencia de duplicado, las 2 `textual_not_declared`, las referencias pendientes, los ciclos y las tres corridas; el botón **Exportar referencias textuales (CSV)** descarga el mismo CSV del paso 4b.

**7. Limpieza**:

```powershell
Remove-Item -Recurse -Force data/demo
Remove-Item Env:ISO_DATABASE_URL, Env:ISO_DOCUMENTS_DIR, Env:ISO_LOG_DIR, Env:ISO_CATALOG_DIR
```

---

## Ideas y próximos pasos

Pendientes acordados que todavía no están implementados. Ninguno cambia el comportamiento actual.

### Arquitectura de la solución completa

| # | Componente | Estado |
|---|---|---|
| 1 | Chatbot + RAG (otro proyecto) | Desarrollado; falta integrarlo por MCP |
| 2 | ISO Trace (este repositorio): trazabilidad documental | Desarrollado |
| 3 | Servidor MCP de ISO Trace: `get_document_citations`, `get_document_citers`, `get_citation_impact`, `get_iso_trace_status` (HTTP con token; `stdio` para pruebas con MCP Inspector) | Implementado ([Servidor MCP](#servidor-mcp-tools-para-chatbots)); falta conectarlo al chatbot |
| 4 | Impacto por tema con grafo de conocimiento (Neo4j + entidades de la organización y extraídas por LLM), con su propio MCP: «si toco el acceso al firewall, ¿qué documentos modifico?» | Por desarrollar, en otro proyecto |

Identificador común a todos los componentes: **`norma/código`** (por ejemplo `SGSI ISO 27001/PR-SGS-410`). Lo usan los metadatos del RAG, las respuestas del MCP y los nodos de Neo4j.

### 1. Puente ISO Trace → Neo4j (capa documental del grafo de conocimiento)

**Objetivo.** Que el grafo de conocimiento del componente 4 arranque con los documentos y las citas que ISO Trace ya calcula, y que las entidades extraídas por el LLM se enganchen a esos **mismos** nodos. Sin este puente, el componente 4 tendría que volver a identificar documentos y citas, y con el tiempo no coincidiría con ISO Trace: códigos distintos, citas faltantes, normas mal asignadas.

**Reglas.**
- SQLite (ISO Trace) es la **fuente de verdad** de documentos y citas. Neo4j recibe una **copia derivada** que se refresca después de cada ingesta.
- El componente 4 es dueño **solo** de su capa (entidades y relaciones con documentos). El import de ISO Trace nunca la toca.
- Este repositorio **no** depende de Neo4j: solo genera archivos (CSV + Cypher). Se respeta la regla de CLAUDE.md que excluye Neo4j del MVP.

**Comando propuesto.**

```bash
iso-trace graph export --format neo4j --output data/export/neo4j
```

**Archivos generados.**

| Archivo | Contenido | Columnas |
|---|---|---|
| `documentos.csv` | Nodos `:Documento` activos | `id` (`norma/código`), `code`, `norma`, `title`, `document_type`, `system_code`, `version`, `file_format`, `extraction_status`, `active` |
| `codigos_citados.csv` | Nodos `:CodigoCitado`: citados sin documento o ambiguos | `code`, `title_hint`, `candidate_normas` |
| `normas.csv` | Nodos `:Norma` | `name` |
| `pertenece.csv` | `(:Documento)-[:PERTENECE_A]->(:Norma)` | `document_id`, `norma` |
| `citas.csv` | `(:Documento)-[:CITA]->(:Documento \| :CodigoCitado)` | `source_id`, `target_id` (o `target_code`), `origin` (`section`/`textual`/`both`), `confidence`, `group`, `occurrences`, `cross_norma`, `pages` |
| `normas_externas.csv` | `(:Documento)-[:CITA_NORMA_EXTERNA]->(:NormaExterna)` | `document_id`, `standard`, `year`, `clause`, `page` |
| `manifest.json` | Metadatos del export | `graph_version`, fecha, totales por tipo |
| `import.cypher` | Script de carga idempotente | Ver abajo |

**Modelo en Neo4j.**

```text
(:Norma {name})
(:Documento {id, code, norma, title, document_type, ...})-[:PERTENECE_A]->(:Norma)
(:Documento)-[:CITA {origin, confidence, group, occurrences, cross_norma, pages, export_version}]->(:Documento)
(:Documento)-[:CITA {...}]->(:CodigoCitado {code})
(:Documento)-[:CITA_NORMA_EXTERNA {clause, year, page}]->(:NormaExterna {standard})

-- Capa del componente 4 (no la escribe ISO Trace):
(:Entidad {nombre, tipo, origen: "organizacion" | "llm"})
(:Documento)-[:TRATA_SOBRE {confianza, pagina, extracto, modelo}]->(:Entidad)
(:Entidad)-[:RELACIONADA_CON]->(:Entidad)
```

**Carga idempotente (`import.cypher`, esquema).**

```cypher
CREATE CONSTRAINT documento_id IF NOT EXISTS FOR (d:Documento) REQUIRE d.id IS UNIQUE;
CREATE CONSTRAINT norma_name IF NOT EXISTS FOR (n:Norma) REQUIRE n.name IS UNIQUE;
CREATE CONSTRAINT codigo_citado IF NOT EXISTS FOR (c:CodigoCitado) REQUIRE c.code IS UNIQUE;

:param version => <graph_version del manifest>

LOAD CSV WITH HEADERS FROM 'file:///documentos.csv' AS row
MERGE (d:Documento {id: row.id})
SET d += row {.code, .norma, .title, .document_type, .system_code, .version, .file_format,
              .extraction_status}, d.active = true, d.export_version = $version;

LOAD CSV WITH HEADERS FROM 'file:///citas.csv' AS row
MATCH (s:Documento {id: row.source_id})
MATCH (t {id: row.target_id})
MERGE (s)-[r:CITA]->(t)
SET r += row {.origin, .confidence, .group, .cross_norma, .pages},
    r.occurrences = toInteger(row.occurrences), r.export_version = $version;

// Lo que ya no existe en ISO Trace: citas borradas y documentos dados de baja.
MATCH ()-[r:CITA]->() WHERE r.export_version < $version DELETE r;
MATCH (d:Documento) WHERE d.export_version < $version SET d.active = false;
```

Un documento dado de baja queda `active = false` y **no se borra**, para no romper las relaciones `TRATA_SOBRE` que el componente 4 haya creado sobre él.

**Consultas que habilita** (el caso del firewall).

```cypher
// 1. Documentos que tratan el tema y quién los cita (hasta 2 saltos), con la norma de cada uno.
MATCH (e:Entidad) WHERE toLower(e.nombre) CONTAINS 'firewall'
MATCH (d:Documento {active: true})-[t:TRATA_SOBRE]->(e)
OPTIONAL MATCH p = (c:Documento {active: true})-[:CITA*1..2]->(d)
RETURN d.id AS trata_el_tema, t.pagina AS pagina,
       collect(DISTINCT c.id) AS lo_citan
ORDER BY d.norma, d.id;

// 2. Solo los impactos que cruzan de norma.
MATCH (e:Entidad {nombre: 'Acceso al firewall'})<-[:TRATA_SOBRE]-(d:Documento)
MATCH (c:Documento)-[r:CITA]->(d) WHERE c.norma <> d.norma
RETURN c.id, d.id, r.origin;
```

**Flujo operativo.**
1. `iso-trace ingest`: actualiza SQLite, el catálogo y las referencias textuales.
2. `iso-trace graph export --format neo4j`: escribe los CSV y `manifest.json` con el `graph_version`.
3. Copiar los archivos a la carpeta `import/` de Neo4j y ejecutar `cypher-shell -f import.cypher`, o hacer que el componente 4 los lea.
4. El componente 4 corre su extracción con el LLM (solo sobre documentos nuevos o modificados: puede usar `sha256` o `graph_version`) y crea o actualiza las relaciones `TRATA_SOBRE`.

Se puede automatizar después de cada ingesta: en el servidor, con un timer de systemd como los de [deploy/systemd](deploy/systemd/); en Docker, como un servicio más del compose.

**Decisiones a tomar cuando arranque el componente 4.**
- ¿Se exportan las menciones textuales de confianza baja? Propuesta: no, igual que en el grafo de ISO Trace (`min_confidence = media`).
- ¿Los `:CodigoCitado` sin documento se cargan o se omiten? Propuesta: cargarlos, porque un tema puede apuntar a un documento que todavía no se incorporó.
- ¿Transferencia por archivos, o el componente 4 consulta el MCP o la API de ISO Trace? Propuesta: archivos para la carga completa; MCP para consultas puntuales del chatbot.
- Alternativa sin código nuevo: `iso-trace graph export --format graphml` + `apoc.import.graphml`. Requiere el plugin APOC y no trae restricciones ni borrado por versión.

**Pruebas previstas** (sin necesitar Neo4j en este repositorio):
- los CSV tienen las columnas y totales esperados (iguales a `iso-trace graph list`);
- los `id` coinciden con los del MCP;
- `import.cypher` es válido;
- en el componente 4, una prueba de integración con un contenedor de Neo4j.

### 2. Enlaces a la web en las respuestas del MCP

Agregar a cada documento de las respuestas del MCP un campo `url` hacia su página de ISO Trace (`/documents/{código}?norma=`, `/impact`, `/modify`, `/graph`), configurado con `ISO_WEB_BASE_URL`; si está vacío, no se incluye.

- **Beneficio:** el usuario del chatbot verifica la evidencia con un clic, y el LLM no inventa enlaces.
- **Requisito:** la web tiene que estar publicada (build del frontend + API detrás de un proxy, idealmente con autenticación) y ser accesible para los usuarios del chatbot.

### 3. Catálogo como recurso MCP

Publicar `isotrace://catalog/{norma}` (códigos, nombres y alias) como *resource* MCP, para que el chatbot o el componente 4 consulten la lista de documentos sin llamar tools.

### 4. Conexión SQLite de solo lectura para el MCP

Abrir la base con `mode=ro` en el proceso del MCP, como defensa adicional a las sesiones que hoy hacen `rollback`.

### 5. Set de evaluación del chatbot

Entre 20 y 30 preguntas reales («¿quién cita a…?», «¿qué cita…?», «si cambio…», «si toco el firewall…») con la tool y el resultado esperados, para medir si el LLM elige bien entre el RAG, ISO Trace y el impacto por tema, y detectar regresiones.

### 6. Contrato del MCP del componente 4

Definirlo desde ya con el mismo formato de documento que el MCP de ISO Trace:

```text
impact_by_topic(description: str, normas?: list[str], depth?: int)
  -> {schema_version, entities: [{nombre, tipo, origen}],
      documents: [{id: "norma/código", reason, evidence: {pagina, extracto}, via: "tema" | "cita"}]}
```

### Pendientes de las referencias textuales

- **Panel para aceptar o descartar menciones:** marcar falsos positivos en la web y que la decisión persista entre ingestas.
- **Página exacta en Word:** convertir DOCX a PDF (LibreOffice sin interfaz) para obtener la página real en lugar de la estimada.
- **Búsqueda de texto completo** (SQLite FTS5) sobre el cuerpo de todos los documentos.
- **Excluir secciones del escaneo textual:** por ejemplo HISTORIAL o CONTROL DE CAMBIOS, donde «Se cambia referencia de X por Y» genera menciones que pueden ser ruido. Configurable en `[textual]`.

---

## Dockerización (futura)

Hoy ISO Trace se despliega en un servidor Linux con systemd ([docs/despliegue.md](docs/despliegue.md)): servidor MCP, ingesta, reintento y respaldo programados y, opcionalmente, la interfaz web y la API detrás de nginx. El objetivo a futuro es correr **la aplicación completa** en contenedores, junto con el chatbot con RAG y, más adelante, el componente de impacto por tema. Esta sección reúne lo que hay que tener en cuenta para que esa migración sea directa.

### Lo que ya está resuelto

No hace falta cambiar el código de la aplicación:
- Toda la configuración va por variables de entorno (`ISO_*`), que tienen prioridad sobre `.env`.
- Las rutas a la base, los documentos, el catálogo y los logs son configurables y quedan fuera del código: cada una pasa a ser un volumen.
- La web llama a la API por la ruta relativa `/api`, así que no se compila con ninguna URL.
- El MCP no guarda estado y no necesita la API.
- El despliegue con systemd ya separa código (`/opt`), estado (`/var/lib`) y documentos (`/srv`), igual que lo harían los volúmenes.
- La plantilla de nginx ([deploy/nginx/iso-trace.conf](deploy/nginx/iso-trace.conf)) sirve casi igual para el contenedor `web`: solo cambia `127.0.0.1:8000` por `api:8000`.
- El chatbot lee la URL del MCP de su `.env`: al pasar a Docker solo cambia de `http://127.0.0.1:8765/mcp` a `http://mcp:8765/mcp`.

### Puntos a tener en cuenta

1. **SQLite compartida entre contenedores (lo más importante).**
   - La API, el MCP y la ingesta abren la misma base. Funciona si comparten un volumen en un **disco local del mismo host**.
   - No funciona bien en NFS, SMB ni carpetas de Windows montadas con Docker Desktop: WAL y los bloqueos fallan.
   - Si algún día hicieran falta varios hosts, habría que pasar a otra base.
2. **El header `Host` del MCP.**
   - En el contenedor, el MCP escucha en `0.0.0.0` (`ISO_MCP_HOST=0.0.0.0`) y el chatbot lo llama por el nombre del servicio (`http://mcp:8765/mcp`).
   - El SDK de MCP solo activa el chequeo de `Host` (protección contra *DNS rebinding*) cuando escucha en `127.0.0.1`, así que en Docker no interfiere.
   - A cambio, **la seguridad depende del token y de no publicar el puerto 8765** (sin `ports:`): solo lo alcanzan los contenedores de la red interna.
3. **Migraciones como paso aparte.** La API y el MCP no migran al arrancar: verifican la versión de la base y, si está desactualizada, no arrancan. En el compose, un servicio `migrate` corre `iso-trace db init` y los demás esperan a que termine (`depends_on: condition: service_completed_successfully`).
4. **Ingesta, reintento y respaldo programados.** Reemplazan a los timers de systemd. Lo más simple: el cron del host ejecuta `docker compose run --rm ingest` (y lo mismo para `retry` y `backup`). Alternativa: un contenedor con un planificador como supercronic. El bloqueo de ingesta está en la base, así que dos corridas no se pisan.
5. **Usuario y permisos.** Las imágenes corren con un usuario no root de UID fijo (por ejemplo 10001), dueño de los volúmenes de datos. Los documentos se montan de solo lectura (`:ro`).
6. **Catálogo editable a mano.** Montarlo como carpeta del host (*bind mount*), no como volumen con nombre, para poder seguir editando los CSV.
7. **Imágenes.**
   - **Backend:** base Debian slim (no Alpine, por las ruedas de PyMuPDF), `uv` copiado de su imagen oficial e instalación con `uv sync --frozen --no-dev`. **Una sola imagen** para `migrate`, `mcp`, `api` e `ingest`, cambiando el comando.
   - **Web:** multi-stage. `npm run build` en una etapa con Node; el resultado se sirve con un nginx que además redirige `/api` al contenedor de la API. Es el único servicio que publica un puerto, con HTTPS y acceso restringido, porque la API no tiene autenticación.
8. **Healthchecks.** La API tiene `/api/health`. El MCP responde 401 sin token: el healthcheck puede verificar ese 401, o se agrega un `/health` sin token que no exponga datos.
9. **Secretos e imagen limpia.** El token va por `env_file` o *secrets* de Docker, nunca dentro de la imagen. Un `.dockerignore` excluye `.env`, `data/`, `samples/`, `golden/`, `node_modules/` y `.venv/`, para que **ningún documento interno quede en la imagen**.
10. **Logs y zona horaria.** Los logs de ingesta y la auditoría del MCP siguen en archivos dentro del volumen de datos; los de uvicorn van a `docker logs`. Fijar `TZ` para que las fechas coincidan con la hora local.
11. **Respaldo.** `deploy/backup.sh` sirve igual: se ejecuta en un contenedor con el volumen de datos montado y `sqlite3` instalado, o desde el host sobre el volumen.

### Servicios previstos

| Servicio | Imagen | Comando | Puertos |
|---|---|---|---|
| `migrate` | `iso-trace` | `iso-trace db init` (corre y termina) | — |
| `mcp` | `iso-trace` | `iso-trace mcp serve` | Ninguno (red interna) |
| `api` | `iso-trace` | `iso-trace api serve` | Ninguno (lo alcanza `web`) |
| `ingest`, `retry` | `iso-trace` | `iso-trace ingest --incremental` (`--retry-failed`), disparados por cron | — |
| `backup` | `iso-trace` | `deploy/backup.sh`, disparado por cron | — |
| `web` | `iso-trace-web` (nginx) | Web compilada + proxy de `/api` | 443 |
| `chatbot` | la del chatbot | — | El que use el chatbot |
| Componente 4 | la suya + Neo4j | Impacto por tema, con su propio MCP | Ninguno (red interna) |

| Volumen | Contenido | Tipo |
|---|---|---|
| `iso-data` | `iso.db` y logs | Volumen con nombre, disco local |
| `./catalog` | Catálogo por norma, editable | Carpeta del host |
| `./documents` | Documentos, una carpeta por norma | Carpeta del host (o montaje SMB), solo lectura |

### Boceto (no probado)

Punto de partida para cuando se encare; los valores de las rutas siguen los de arriba.

```dockerfile
# Dockerfile (backend: una imagen para migrate, mcp, api, ingest)
FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:<versión> /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends sqlite3 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock README.md alembic.ini ./
COPY backend ./backend
COPY deploy ./deploy
RUN uv sync --frozen --no-dev && useradd --uid 10001 --no-create-home isotrace
ENV PATH="/app/.venv/bin:$PATH" \
    ISO_DATABASE_URL=sqlite:////data/iso.db ISO_LOG_DIR=/data/logs \
    ISO_CATALOG_DIR=/catalog ISO_DOCUMENTS_DIR=/documents \
    ISO_MCP_HOST=0.0.0.0 ISO_API_HOST=0.0.0.0
USER isotrace
```

```yaml
# docker-compose.yml (extracto)
x-iso: &iso
  image: iso-trace
  env_file: iso-trace.env           # ISO_MCP_TOKEN y lo que cambie; nunca en Git
  volumes:
    - iso-data:/data
    - ./catalog:/catalog
    - ./documents:/documents:ro
services:
  migrate: { <<: *iso, command: ["iso-trace", "db", "init"] }
  mcp:
    <<: *iso
    command: ["iso-trace", "mcp", "serve"]
    depends_on: { migrate: { condition: service_completed_successfully } }
    restart: unless-stopped         # sin "ports": solo red interna
  ingest: { <<: *iso, command: ["iso-trace", "ingest", "--incremental"], profiles: ["jobs"] }
  chatbot:
    image: chatbot-rag
    environment: { ISO_MCP_URL: "http://mcp:8765/mcp" }
    env_file: chatbot.env           # incluye ISO_MCP_TOKEN
    depends_on: [mcp]
volumes:
  iso-data:
```

El servicio `ingest` lleva `profiles: ["jobs"]` para que `docker compose up` no lo arranque; lo dispara el cron del host con `docker compose run --rm ingest`.

### Qué preparar desde ahora

- Mantener la separación de carpetas del despliegue actual: al migrar, `/var/lib/iso-trace` pasa al volumen `iso-data`, el catálogo a `./catalog` y los documentos a `./documents`, copiándolos tal cual.
- Que el chatbot tome la URL y el token del MCP de variables de entorno, sin valores fijos en su código.
- No agregar a ISO Trace dependencias de rutas absolutas ni de servicios del host: todo lo nuevo, configurable por `ISO_*`.

---

## Confidencialidad

- Los documentos de la organización son **confidenciales**. `samples/`, `data/` y `golden/` están en `.gitignore` y nunca deben subirse al repositorio.
- La API no tiene autenticación en el MVP y escucha solo en `127.0.0.1`. Para usar la web en el servidor sin publicarla, alcanza con un túnel SSH ([docs/despliegue.md](docs/despliegue.md), paso 10A). Para que la usen otras PC se publica detrás de nginx con HTTPS, limitando por IP y, si se accede desde afuera de la red, con usuario y contraseña (paso 10B).
- La API nunca entrega los archivos originales, solo metadatos y extractos de evidencia.
- El servidor MCP exige token en HTTP y, en el servidor Linux, escucha solo en `127.0.0.1`. Sus respuestas (títulos, páginas y extractos) llegan al proveedor del LLM del chatbot: si no está permitido, `ISO_MCP_INCLUDE_EXCERPTS=false`. Su auditoría nunca registra extractos.
- Los tokens y credenciales van en `.env` (fuera de Git), nunca en el código, en una imagen de Docker ni en mensajes.

---

## Documentación

| Documento | Contenido |
|---|---|
| [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) | Plan técnico completo: arquitectura, modelo de datos, algoritmo de extracción, API, UI, fases y criterios de aceptación |
| [CLAUDE.md](CLAUDE.md) | Reglas del proyecto |
| [.claude/skills/iso-trazabilidad/SKILL.md](.claude/skills/iso-trazabilidad/SKILL.md) | Contrato detallado del extractor |
| [docs/api.md](docs/api.md) | Referencia de la API REST: rutas, parámetros, errores y ejemplos |
| [docs/architecture.md](docs/architecture.md) | Capas, flujo de ingesta, grafo e impacto, decisiones y niveles de prueba |
| [docs/data-model.md](docs/data-model.md) | Tablas, estados de extracción, garantías del esquema y migraciones |
| [docs/operations.md](docs/operations.md) | Instalación, operación diaria, ingesta programada, interpretación de incidencias, set de referencia, copias de seguridad y rendimiento |
| [docs/despliegue.md](docs/despliegue.md) | Despliegue en un servidor Linux, paso a paso: carpetas, uv, `.env` de producción, servicios systemd (MCP, ingesta, reintento y respaldo), conexión del chatbot, interfaz web por túnel SSH o con nginx (opcional), operación y problemas frecuentes |
| [docs/prueba-mcp-llm.md](docs/prueba-mcp-llm.md) | Prueba de punta a punta del MCP con el LLM local (`scripts/prueba_mcp_llm.py`): el modelo elige y llama las tools y se verifica tool, argumentos y respuesta |
| [docs/ubicaciones-servidor.md](docs/ubicaciones-servidor.md) | Mapa del servidor: en qué ruta queda cada archivo (código, `.env`, datos, servicios, nginx, claves de GitHub, proxy) y cómo traer una versión nueva de Git |
| [deploy/README.md](deploy/README.md) | Qué es cada plantilla de `deploy/`, adónde se copia y en qué paso se usa |
| [docs/integracion-chatbot-mcp.md](docs/integracion-chatbot-mcp.md) | Para el equipo del chatbot con RAG: conexión al MCP, cambios en el código y en el prompt, criterios y preguntas de evaluación |
