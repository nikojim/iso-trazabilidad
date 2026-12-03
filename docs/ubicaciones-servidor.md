# Dónde queda cada cosa en el servidor

Esta guía es un mapa del servidor Linux una vez instalado ISO Trace según [despliegue.md](despliegue.md): en qué ruta queda cada archivo, quién es su dueño y qué paso de la guía lo crea. Al final explica [cómo traer una versión nueva de Git](#actualizar-el-código-desde-git) y desde qué directorio hacerlo.

Las rutas son las de la guía. Si al instalar elegiste otras carpetas, valen las que figuran en `/opt/iso-trace/app/.env` y en las copias de `/etc/systemd/system/`.

## Vista general

```text
/opt/iso-trace/                      home del usuario isotrace
├── app/                             el clon de Git (código)
│   ├── .env                         configuración y token del MCP
│   ├── .venv/                       Python y dependencias (bin/iso-trace)
│   ├── deploy/                      plantillas (los originales; las copias activas están en /etc)
│   └── frontend/dist/               web compilada (solo con el paso 10)
├── .ssh/                            deploy key de GitHub
└── .local/share/uv/python/          Python 3.13 instalado por uv

/var/lib/iso-trace/                  datos (lo único donde escriben los servicios)
├── iso.db                           la base SQLite
├── catalog/                         catálogo por norma (CSV editables)
└── logs/                            log de cada ingesta y auditoría del MCP

/srv/iso-trace/documents/            documentos de entrada, una carpeta por norma
/var/backups/iso-trace/              respaldos diarios (solo producción)
/var/www/iso-trace/                  web que entrega nginx (solo paso 10B)

/etc/systemd/system/iso-trace-*      servicios y timers activos
/etc/nginx/conf.d/iso-trace.conf     sitio de nginx (solo paso 10B)
```

Todo lo de ISO Trace pertenece al usuario de sistema **`isotrace`**. Tu usuario lo administra con `sudo`.

## Código y configuración

| Ruta | Qué es | Dueño | Paso |
|---|---|---|---|
| `/opt/iso-trace/app` | El clon de Git. Se puede borrar y volver a clonar: no guarda datos | `isotrace` | 3 |
| `/opt/iso-trace/app/.env` | La configuración del servidor: rutas de la base, los documentos, el catálogo y los logs, y el token del MCP. Permisos 600. Git lo ignora | `isotrace` | 5 |
| `/opt/iso-trace/app/.venv` | El entorno de Python con las dependencias exactas de `uv.lock`. El comando es `.venv/bin/iso-trace` | `isotrace` | 4 |
| `/opt/iso-trace/app/deploy/` | Las **plantillas** de systemd, nginx y el `.env`, y los scripts `update.sh` y `backup.sh`. Las plantillas no se usan desde acá: se copian a `/etc` | `isotrace` | 3 |
| `/opt/iso-trace/app/frontend/node_modules` | Dependencias de la web (solo con el paso 10) | `isotrace` | 10A.1 / 10.2 |
| `/opt/iso-trace/app/frontend/dist` | La web compilada. Con el túnel SSH la entrega `iso-trace-web` desde acá; con nginx se copia a `/var/www/iso-trace` | `isotrace` | 10A.1 / 10.2 |
| `~/.bashrc` de **tu** usuario | El alias `iso-trace`, que ejecuta `/opt/iso-trace/app/.venv/bin/iso-trace` como `isotrace` | tu usuario | 4 |

## Datos

Lo único donde escriben los servicios (`ReadWritePaths=/var/lib/iso-trace` en las unidades de systemd).

| Ruta | Qué es | Paso |
|---|---|---|
| `/var/lib/iso-trace/iso.db` | La base SQLite: documentos, referencias, corridas, incidencias. Tiene que estar en un disco local | 6.3 |
| `/var/lib/iso-trace/iso.db-wal`, `iso.db-shm` | Archivos auxiliares de SQLite mientras la base está en uso. No se borran con los servicios corriendo | — |
| `/var/lib/iso-trace/catalog/<norma>.csv` | El catálogo de cada norma (código, nombre, alias). Se edita a mano; la ingesta conserva lo editado | 6.2 / 6.3 |
| `/var/lib/iso-trace/catalog/exclusiones.txt` | Títulos que la búsqueda textual ignora | 6.2 |
| `/var/lib/iso-trace/logs/ingest-NNNNN-fecha.log` | Un log por cada ingesta (también las programadas y los `--dry-run`) | 6.3 |
| `/var/lib/iso-trace/logs/mcp-AAAAMMDD.log` | Auditoría del MCP: qué tool se llamó y con qué resultado, un archivo por día | 7 |

## Documentos y respaldos

| Ruta | Qué es | Paso |
|---|---|---|
| `/srv/iso-trace/documents/<norma>/…` | Los documentos de entrada. Cada carpeta de primer nivel es una norma. Copiados (opción A) o una carpeta de Windows montada en solo lectura (opción B) | 6.1 |
| `/etc/iso-trace-smb.cred` | *Solo con la opción B:* usuario y contraseña de la carpeta compartida. Permisos 600, dueño root | 6.1 |
| `/etc/fstab` | *Solo con la opción B:* la línea que monta la carpeta compartida en `/srv/iso-trace/documents` | 6.1 |
| `/var/backups/iso-trace/iso-AAAA-MM-DD.db` | *Solo producción:* respaldo diario de la base (se conservan 14 días) | 11.2 |
| `/var/backups/iso-trace/catalog-AAAA-MM-DD.tar.gz` | *Solo producción:* respaldo diario del catálogo | 11.2 |

## Servicios (systemd)

Las copias **activas** están en `/etc/systemd/system/`. Los originales de `/opt/iso-trace/app/deploy/systemd/` son solo plantillas: editarlos no cambia nada.

| Archivo en `/etc/systemd/system/` | Qué hace | Paso |
|---|---|---|
| `iso-trace-mcp.service` | El servidor MCP en `127.0.0.1:8765` | 7 |
| `iso-trace-api.service` | La API REST en `127.0.0.1:8000`, para la web | 7 (se copia) y 10 (se activa) |
| `iso-trace-web.service` | *Solo túnel SSH:* la web (`vite preview`) en `127.0.0.1:4173` | 10A.2 |
| `iso-trace-ingest.service` + `.timer` | *Solo producción:* ingesta incremental, domingos 01:00 | 11.1 |
| `iso-trace-retry.service` + `.timer` | *Solo producción:* reintento de documentos fallidos, domingos 03:00 | 11.1 |
| `iso-trace-backup.service` + `.timer` | *Solo producción:* respaldo diario, 02:30 | 11.2 |

Los mensajes de los servicios no van a un archivo: se ven con `journalctl -u <servicio>` (por ejemplo `journalctl -u iso-trace-mcp -n 50`).

## Interfaz web (paso 10, opcional)

| Ruta | Qué es | Con |
|---|---|---|
| `/opt/iso-trace/app/frontend/dist` | La web compilada que entrega `iso-trace-web` (`vite preview`) | 10A (túnel SSH) |
| `C:\Users\<tu_usuario_de_Windows>\.ssh\config` en **tu PC** | La entrada `Host iso-trace` con `LocalForward 4173 127.0.0.1:4173`: el túnel que se abre con `ssh -N iso-trace` | 10A (túnel SSH) |
| `/var/www/iso-trace` | La copia de la web que entrega nginx | 10B |
| `/etc/nginx/conf.d/iso-trace.conf` | El sitio de nginx (copia editada de la plantilla) | 10B |
| `/etc/pki/tls/certs/iso-trace.crt` | El certificado HTTPS | 10B |
| `/etc/pki/tls/private/iso-trace.key` | La clave del certificado. Permisos 600 | 10B |
| `/etc/nginx/iso-trace.htpasswd` | Usuarios y contraseñas de la web, si se activaron | 10B |
| `/var/log/nginx/access.log`, `error.log` | Quién entra a la web y los errores de nginx | 10B |

## Acceso a GitHub y herramientas

| Ruta | Qué es | Paso |
|---|---|---|
| `/opt/iso-trace/.ssh/id_ed25519` (y `.pub`) | La deploy key: solo puede **leer** el repositorio | 3 |
| `/opt/iso-trace/.ssh/config` | *Solo con proxy:* lleva SSH a GitHub por el puerto 443 a través del proxy | 3 |
| `/opt/iso-trace/.gitconfig` | *Solo con la alternativa HTTPS:* proxy de git y cómo guardar la credencial | 3 |
| `/opt/iso-trace/.git-credentials` | *Solo con la alternativa HTTPS:* el token de GitHub, en texto plano. Permisos 600 | 3 |
| `/opt/iso-trace/.local/share/uv/python/` | El Python 3.13 que instaló `uv`. No toca el Python del sistema | 4 |
| `/opt/iso-trace/.cache/`, `/opt/iso-trace/.npm/` | Cachés de `uv` y `npm`. Se pueden borrar | 4 / 10 |
| `/usr/local/bin/uv` | El instalador de Python y dependencias | 1 |

## Sistema (proxy)

Solo si el servidor sale a internet por un proxy (paso 0).

| Ruta | Qué es |
|---|---|
| `/etc/profile.d/proxy.sh` | Las variables del proxy para todas las sesiones, con `no_proxy` para `127.0.0.1` y `localhost` |
| `/etc/sudoers.d/proxy` | Hace que `sudo` conserve esas variables |
| `/etc/dnf/dnf.conf` | La línea `proxy=`, si `dnf` la necesitó |

## El chatbot

No es parte de ISO Trace, pero lo usa:

| Ruta | Qué es | Paso |
|---|---|---|
| `/opt/chatbot-rag/app/.env` | Lleva `ISO_MCP_URL` y una copia de `ISO_MCP_TOKEN`. Si se cambia el token de ISO Trace, hay que cambiarlo también acá | 9 |

## Puertos

Todos escuchan solo en `127.0.0.1`, salvo nginx.

| Puerto | Quién | Cuándo |
|---|---|---|
| 8765 | MCP | Siempre |
| 8000 | API (`iso-trace-api`) | Siempre, con el paso 10 |
| 4173 | Web (`iso-trace-web`) | Siempre, con el túnel SSH (10A) |
| 443 y 80 | nginx, abiertos en firewalld | Solo con el paso 10B |

---

## Actualizar el código desde Git

En el servidor hay **un solo clon**: `/opt/iso-trace/app`. Es el que usan todos los servicios, y su dueño es `isotrace`. Ese usuario también tiene la deploy key de GitHub (o el token). Por eso Git se ejecuta **siempre como `isotrace`** y **siempre sobre `/opt/iso-trace/app`**, nunca con tu usuario ni como root.

### Lo recomendado: `update.sh`

```bash
cd /tmp
sudo /opt/iso-trace/app/deploy/update.sh
```

Se puede ejecutar desde cualquier directorio, porque el script usa rutas completas. `cd /tmp` evita el aviso `could not change directory`, que aparece cuando `isotrace` no puede entrar a la carpeta donde estás parado (tu carpeta personal es privada).

El script hace todo lo que hace falta después de traer el código: `git pull` como `isotrace`, actualiza las dependencias de Python, recompila la web si está instalada, migra la base (`iso-trace db init`) y reinicia el MCP (y la API y la web, si están instaladas). Detalle en [despliegue.md](despliegue.md#actualizar-a-una-versión-nueva).

### A mano, si hace falta

Solo traer el código, sin aplicarlo:

```bash
cd /tmp
sudo -u isotrace git -C /opt/iso-trace/app pull --ff-only
```

`-C /opt/iso-trace/app` le indica a Git en qué clon trabajar, así que no hace falta pararse en esa carpeta. Después de un `pull` a mano, para que el cambio quede aplicado:

```bash
sudo -u isotrace -H /usr/local/bin/uv --directory /opt/iso-trace/app sync --frozen --no-dev   # si cambiaron dependencias
iso-trace db init                                                                             # si cambió la base
sudo systemctl restart iso-trace-mcp                                                          # siempre
```

Si usás la web, hay que recompilarla (10A.1 o 10.2) y reiniciar `iso-trace-api` (y `iso-trace-web` con el túnel SSH). Por todo esto conviene usar `update.sh`.

### Lo que no hay que hacer

| No | Por qué |
|---|---|
| `git pull` con tu usuario o con `sudo git …` dentro de `/opt/iso-trace/app` | Los archivos nuevos quedan con otro dueño y los servicios no pueden leerlos. Además, Git avisa `dubious ownership`, y ni tu usuario ni root tienen la deploy key |
| Editar archivos dentro de `/opt/iso-trace/app` (salvo `.env`) | El próximo `pull` falla por cambios locales. Ver cuáles hay con `sudo -u isotrace git -C /opt/iso-trace/app status` |
| Editar las plantillas de `deploy/systemd/` o `deploy/nginx/` en el clon | No tiene efecto: systemd y nginx usan las copias de `/etc`. Si una actualización cambia una plantilla, hay que volver a copiarla (ver [despliegue.md](despliegue.md#actualizar-a-una-versión-nueva)) |
| Tener otro clon (por ejemplo en tu carpeta personal) y esperar que los servicios lo usen | Los servicios solo usan `/opt/iso-trace/app` |
