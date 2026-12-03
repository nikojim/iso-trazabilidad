# Plantillas de despliegue (servidor Linux)

Archivos listos para copiar a un servidor Linux con **CentOS Stream 9** (sirven igual para
RHEL, Rocky y Alma 9). No se ejecutan en la PC de desarrollo.
La guía paso a paso está en [docs/despliegue.md](../docs/despliegue.md).

| Archivo | Para qué | Adónde va | Paso de la guía |
|---|---|---|---|
| `env.production.example` | Configuración del servidor (rutas y token del MCP) | `/opt/iso-trace/app/.env` | 5 |
| `systemd/iso-trace-mcp.service` | Mantiene corriendo el servidor MCP para el chatbot | `/etc/systemd/system/` | 7 |
| `systemd/iso-trace-ingest.service` + `.timer` | Ingesta incremental semanal, domingos 01:00 | `/etc/systemd/system/` | 7 |
| `systemd/iso-trace-retry.service` + `.timer` | Reintento de documentos fallidos, domingos 03:00 | `/etc/systemd/system/` | 7 |
| `systemd/iso-trace-backup.service` + `.timer` | Respaldo diario de la base y el catálogo, 02:30 | `/etc/systemd/system/` | 7 |
| `systemd/iso-trace-api.service` | *Opcional:* API REST que usa la interfaz web | `/etc/systemd/system/` | 10 |
| `nginx/iso-trace.conf` | *Opcional:* nginx, publica la web y la API por HTTPS y controla quién entra | `/etc/nginx/conf.d/` | 10 |
| `backup.sh` | Script de respaldo (lo ejecuta el timer) | Se usa desde el clon | — |
| `update.sh` | Actualiza el servidor a la última versión de Git (y la web, si está instalada) | Se ejecuta desde el clon | Operación |

Un `.service` describe un programa (qué ejecutar, con qué usuario); un `.timer` dice cuándo
ejecutar el `.service` de su mismo nombre. Cada archivo explica en su encabezado qué hace,
cómo activarlo y qué se puede cambiar. Las ediciones se hacen en las copias de
`/etc/systemd/system/` y `/etc/nginx/conf.d/`, no en el clon.

Los pasos 1 a 9 de la guía instalan lo básico (MCP para el chatbot, ingesta y respaldo). El paso 10
(opcional) publica la interfaz web con nginx.
