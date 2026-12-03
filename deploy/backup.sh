#!/usr/bin/env bash
# ISO Trace - respaldo de la base SQLite y del catálogo
#
# Uso      : lo ejecuta iso-trace-backup.timer todos los días. A mano:
#            sudo systemctl start iso-trace-backup
# Qué hace : copia la base con la API de respaldo de SQLite (segura aunque la base esté en
#            uso; copiar el archivo no lo es), comprime el catálogo y borra los respaldos viejos.
# Resultado: /var/backups/iso-trace/iso-AAAA-MM-DD.db y catalog-AAAA-MM-DD.tar.gz
# Variables: ISO_DATA_DIR (/var/lib/iso-trace), ISO_BACKUP_DIR (/var/backups/iso-trace),
#            ISO_BACKUP_KEEP_DAYS (14)
set -euo pipefail

data_dir="${ISO_DATA_DIR:-/var/lib/iso-trace}"
backup_dir="${ISO_BACKUP_DIR:-/var/backups/iso-trace}"
keep_days="${ISO_BACKUP_KEEP_DAYS:-14}"
stamp="$(date +%F)"

mkdir -p "$backup_dir"
# .backup usa la API de respaldo de SQLite: es seguro con la base en uso (copiar el archivo no).
sqlite3 "$data_dir/iso.db" ".backup '$backup_dir/iso-$stamp.db'"
if [ -d "$data_dir/catalog" ]; then
    tar -czf "$backup_dir/catalog-$stamp.tar.gz" -C "$data_dir" catalog
fi
find "$backup_dir" -maxdepth 1 -type f \( -name 'iso-*.db' -o -name 'catalog-*.tar.gz' \) \
    -mtime +"$keep_days" -delete
echo "Respaldo listo en $backup_dir ($stamp)"
