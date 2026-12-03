#!/usr/bin/env bash
# ISO Trace - actualizar el servidor a la última versión de Git
#
# Uso      : sudo /opt/iso-trace/app/deploy/update.sh
#            (otra rama: sudo ISO_BRANCH=nombre /opt/iso-trace/app/deploy/update.sh)
# Qué hace : 1. trae el código nuevo de Git
#            2. actualiza las dependencias de Python
#            3. pausa la ingesta programada y espera a que termine la que esté en curso
#            4. aplica las migraciones de la base (iso-trace db init)
#            5. reinicia el servidor MCP y reactiva la ingesta
#            Si la web está instalada (iso-trace-api habilitado, paso 10 de la guía), además
#            compila la web, la copia a /var/www/iso-trace y reinicia la API.
# Se puede volver a correr si algo falla a mitad de camino.
set -euo pipefail

app_dir="${ISO_APP_DIR:-/opt/iso-trace/app}"
branch="${ISO_BRANCH:-main}"
web_dir="${ISO_WEB_DIR:-/var/www/iso-trace}"
as_app() { sudo -u isotrace -H "$@"; }
# En CentOS/RHEL, sudo no busca en /usr/local/bin (secure_path), donde se instala uv.
uv_bin="${ISO_UV_BIN:-$(command -v uv 2>/dev/null || echo /usr/local/bin/uv)}"

if [ "$(id -u)" -ne 0 ]; then
    echo "Ejecutar con sudo" >&2
    exit 1
fi

echo "== 1. Código ($branch)"
as_app git -C "$app_dir" fetch --prune origin
as_app git -C "$app_dir" checkout "$branch"
as_app git -C "$app_dir" pull --ff-only origin "$branch"

echo "== 2. Dependencias de Python"
cd "$app_dir"
as_app "$uv_bin" sync --frozen --no-dev

with_web=false
if systemctl is-enabled --quiet iso-trace-api 2>/dev/null; then
    with_web=true
    echo "== 2b. Interfaz web"
    cd "$app_dir/frontend"
    as_app npm ci --no-audit --no-fund
    as_app npm run build
    rsync -a --delete "$app_dir/frontend/dist/" "$web_dir/"
    # SELinux (CentOS/RHEL): etiqueta httpd_sys_content_t para que nginx pueda leer la web
    if command -v restorecon >/dev/null 2>&1; then restorecon -R "$web_dir"; fi
    cd "$app_dir"
fi

echo "== 3. Pausa de la ingesta programada"
systemctl stop iso-trace-ingest.timer iso-trace-retry.timer
while systemctl is-active --quiet iso-trace-ingest.service iso-trace-retry.service; do
    echo "Esperando a que termine la ingesta en curso..."
    sleep 10
done

echo "== 4. Migraciones de la base"
# El MCP y la API no migran al arrancar: verifican la versión de la base y no arrancan si está desactualizada.
as_app .venv/bin/iso-trace db init

echo "== 5. Servicios"
services="iso-trace-mcp"
if [ "$with_web" = true ]; then services="$services iso-trace-api"; fi
systemctl restart $services
systemctl start iso-trace-ingest.timer iso-trace-retry.timer
sleep 3
systemctl --no-pager --lines=0 status $services
echo "Listo: $(as_app git -C "$app_dir" log -1 --format='%h %s')"
