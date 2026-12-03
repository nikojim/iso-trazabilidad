# Plantillas de despliegue (servidor Linux)

Archivos listos para copiar a un servidor Linux con **CentOS Stream 9** (sirven igual para
RHEL, Rocky y Alma 9). No se ejecutan en la PC de desarrollo.
La guía paso a paso está en [docs/despliegue.md](../docs/despliegue.md); el mapa de dónde queda cada archivo en el servidor, en [docs/ubicaciones-servidor.md](../docs/ubicaciones-servidor.md).

| Archivo | Para qué | Adónde va | Paso de la guía |
|---|---|---|---|
| `env.production.example` | Configuración del servidor (rutas y token del MCP) | `/opt/iso-trace/app/.env` | 5 |
| `systemd/iso-trace-mcp.service` | Mantiene corriendo el servidor MCP para el chatbot | `/etc/systemd/system/` | 7 |
| `systemd/iso-trace-ingest.service` + `.timer` | *Solo producción:* ingesta incremental semanal, domingos 01:00 | `/etc/systemd/system/` | 11 |
| `systemd/iso-trace-retry.service` + `.timer` | *Solo producción:* reintento de documentos fallidos, domingos 03:00 | `/etc/systemd/system/` | 11 |
| `systemd/iso-trace-backup.service` + `.timer` | *Solo producción:* respaldo diario de la base y el catálogo, 02:30 | `/etc/systemd/system/` | 11 |
| `systemd/iso-trace-api.service` | *Opcional:* API REST que usa la interfaz web | `/etc/systemd/system/` | 7 (se copia) y 10 (se activa) |
| `systemd/iso-trace-web.service` | *Opcional, solo túnel SSH:* mantiene corriendo la web en `127.0.0.1:4173` para entrar por túnel SSH | `/etc/systemd/system/` | 10A |
| `nginx/iso-trace.conf` | *Opcional:* nginx, publica la web y la API por HTTPS y controla quién entra | `/etc/nginx/conf.d/` | 10B |
| `backup.sh` | Script de respaldo (lo ejecuta el timer en producción; en desarrollo, a mano si hace falta) | Se usa desde el clon | 11 |
| `update.sh` | Actualiza el servidor a la última versión de Git (y la web, si está instalada); pausa la ingesta programada solo si está activada | Se ejecuta desde el clon | Operación |

Un `.service` describe un programa (qué ejecutar, con qué usuario); un `.timer` dice cuándo
ejecutar el `.service` de su mismo nombre. Cada archivo explica en su encabezado qué hace,
cómo activarlo y qué se puede cambiar. Las ediciones se hacen en las copias de
`/etc/systemd/system/` y `/etc/nginx/conf.d/`, no en el clon.

Los pasos 0 a 9 de la guía instalan lo común a desarrollo y producción: el MCP para el chatbot y la
CLI, con la ingesta a mano. El paso 10 (opcional en los dos) permite usar la interfaz web: siempre levantada en el servidor y accesible por un túnel SSH, sin nginx (10A), o publicada con nginx (10B). El
paso 11 es **solo para producción**: ingesta y reintento programados y respaldo diario.
