# ISO Trace — Trazabilidad documental ISO

ISO Trace procesa los documentos del sistema de gestión de calidad ISO (PDF, Word y planillas Excel), identifica las referencias que cada documento declara en su sección **REFERENCIAS** y las que menciona en el cuerpo del texto (**referencias textuales**), y construye un grafo dirigido de relaciones. Con ese grafo responde una pregunta concreta: **si modifico este documento, ¿qué otros documentos podrían necesitar revisión?**

> **Estado: MVP completo (fases 1 a 7 del [plan de implementación](docs/IMPLEMENTATION_PLAN.md)).** Funcionan la CLI (base, extracción, ingesta incremental con log por corrida, grafo único organizado por norma, impacto, exportación, validación y set de referencia), la API REST de consulta y la interfaz web. Además: catálogo de documentos por norma, editable a mano, y referencias textuales (menciones en el cuerpo, por código o por nombre) con su página, distinguidas en la interfaz. Queda pendiente anotar el set de referencia sobre los documentos reales para medir precisión y recall (ver [docs/operations.md](docs/operations.md)).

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

- **Formatos**: `.pdf` con texto seleccionable y `.docx`. Los PDF escaneados se detectan y se marcan como `requires_ocr` (el MVP no incluye OCR). Cualquier otra extensión se omite.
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
    F[(PDF / DOCX)] --> CLI[CLI Typer]
    CLI --> X[Extractor<br/>PyMuPDF · python-docx]
    X --> S[Sincronización<br/>por documento]
    S --> DB[(SQLite)]
    DB --> G[Grafo NetworkX<br/>e impacto]
    G --> API[FastAPI<br/>solo lectura]
    API --> UI[React · MUI<br/>Cytoscape.js]
```

| Área | Tecnología |
|---|---|
| Backend | Python ≥ 3.13, FastAPI, Pydantic v2, SQLAlchemy 2.x, Alembic, Typer |
| Base de datos | SQLite (fuente de verdad; `foreign_keys=ON`, WAL) |
| Procesamiento documental | PyMuPDF (PDF), python-docx (DOCX), expresiones regulares |
| Grafo | NetworkX (`DiGraph`) |
| Frontend | React, TypeScript, Vite, Material UI, Cytoscape.js, TanStack Query |
| Calidad | pytest, Vitest, Ruff |

No se usan LLM, embeddings, RAG, LangChain ni Neo4j.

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
      config.py     # configuración por entorno
    migrations/     # Alembic
    tests/          # unit, integration, e2e, real
  frontend/
    src/{api,components,pages,graph,types}/
  data/             # documentos, iso.db, logs y catálogo por norma (fuera de Git)
  docs/             # plan de implementación y documentación técnica
  pyproject.toml
  .env.example
```

---

## Instalación

Requisitos: Python 3.13 o superior con [uv](https://docs.astral.sh/uv/), y Node.js LTS.

```bash
# Backend
uv sync
cp .env.example .env
uv run iso-trace db init

# Frontend
cd frontend
npm ci
```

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
| `ISO_API_HOST` | `127.0.0.1` | Interfaz donde escucha la API |
| `ISO_CORS_ORIGINS` | `http://localhost:5173` | Orígenes permitidos para el frontend |
| `ISO_CATALOG_DIR` | `data/catalog` | Catálogo por norma (un CSV editable por norma) y `exclusiones.txt` |
| `ISO_MASTER_LISTS` | — | Listas maestras a validar al final de cada ingesta: `norma=CÓDIGO`, separadas por `;` (por ejemplo `SGSA ISO 20000=LC-SGSA-915`) |
| `ISO_EXTRACTION_CONFIG` | — | TOML opcional: alias de encabezados, terminadores y subgrupos (`[referencias]`) y búsqueda textual (`[textual]`) |
| `ISO_REAL_SAMPLES_DIR` | — | Documentos reales para las pruebas opcionales |
| `ISO_GOLDEN_SET` | — | CSV local con las referencias esperadas |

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

## Confidencialidad

- Los documentos de la organización son **confidenciales**. `samples/`, `data/` y `golden/` están en `.gitignore` y nunca deben subirse al repositorio.
- La API no tiene autenticación en el MVP y escucha solo en `127.0.0.1`. Para exponerla en una red hay que ponerla detrás de un proxy inverso con autenticación.
- La API nunca entrega los archivos originales, solo metadatos y extractos de evidencia.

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
