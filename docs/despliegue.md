# Despliegue de ISO Trace en un servidor Linux (CentOS Stream 9)

Esta guía instala ISO Trace en un servidor Linux para que el **chatbot con RAG, que corre en el mismo servidor**, use sus tools por MCP. Está escrita para seguirla de arriba hacia abajo: cada paso dice para qué sirve, qué comandos ejecutar y cómo comprobar que salió bien.

La guía sirve para dos tipos de servidor:

| Servidor | Qué se instala | Pasos |
|---|---|---|
| **Desarrollo** | El MCP para el chatbot y la CLI. La ingesta se corre a mano cuando hace falta; no hay respaldo automático | 0 a 9 |
| **Producción** | Lo mismo, más la ingesta y el reintento programados y el respaldo diario | 0 a 9 y **11** |

Los pasos 0 a 9 son comunes. Lo que es **solo de producción** está junto en el [paso 11](#paso-11-solo-producción-ingesta-programada-y-respaldos): un servidor de desarrollo pasa a producción haciendo solo ese paso. El **paso 10 es opcional** en los dos: permite usar la interfaz web desde el navegador, ya sea por un túnel SSH, sin nginx (10A), o publicada con nginx para otras personas de la red o de afuera (10B).

## Qué queda funcionando

| Pieza | Qué hace | Cómo corre | En |
|---|---|---|---|
| **Servidor MCP** | Responde las tools del chatbot (`get_document_citations`, `get_document_citers`, `get_citation_impact`, `get_iso_trace_status`) | Servicio permanente, solo accesible desde el propio servidor (`127.0.0.1:8765`), con token | Desarrollo y producción |
| **CLI `iso-trace`** | Ingesta a mano y administración: ver corridas, incidencias, impacto, catálogo… | A mano, por SSH | Desarrollo y producción |
| **Ingesta incremental programada** | Lee los documentos nuevos o modificados y actualiza la base | Domingos a las 01:00 | Solo producción (paso 11) |
| **Reintento programado** | Vuelve a procesar los documentos que fallaron o quedaron a revisar | Domingos a las 03:00 | Solo producción (paso 11) |
| **Respaldo** | Copia la base y el catálogo | Todos los días a las 02:30 | Solo producción (paso 11) |
| *Opcional (paso 10):* **interfaz web + API** | Búsqueda, detalle, impacto, grafo y calidad en el navegador | Servicios permanentes en el servidor: por túnel SSH (10A) o publicada por nginx con HTTPS (10B). En los dos casos la web pide los datos a la API (`127.0.0.1:8000`) | Cualquiera de los dos |

Sin el paso 10, la web se puede seguir usando en la PC de desarrollo. Más adelante, todo esto puede pasar a contenedores: ver «Dockerización» en el [README](../README.md#dockerización-futura).

```text
┌──────────────────────── servidor Linux ─────────────────────────┐
│                                                                 │
│  chatbot con RAG ──HTTP + token──► iso-trace-mcp (127.0.0.1:8765)│
│                                           │ lee                 │
│  iso-trace ingest (a mano)                │                     │
│  iso-trace-ingest (semanal, producción) ──escribe──► /var/lib/iso-trace/iso.db
│          │ lee                                                  │
│          └── /srv/iso-trace/documents/<norma>/...               │
└─────────────────────────────────────────────────────────────────┘
```

## Antes de empezar

Necesitás:
- Un servidor con **CentOS Stream 9** y un usuario con `sudo`. La guía también sirve tal cual para RHEL 9, Rocky Linux 9 y AlmaLinux 9. Para Ubuntu o Debian, ver [Otras distribuciones](#otras-distribuciones-ubuntu-o-debian).
- Acceso al repositorio de GitHub desde el servidor.
- Los documentos ISO, organizados en una carpeta por norma, como en tu PC (`data/documents/<norma>/…`).
- Unos 30–45 minutos.

Para la instalación básica no hace falta Node.js, nginx ni abrir puertos. El paso 10 (opcional) agrega Node.js; si la web se publica con nginx (10B), también nginx y un certificado HTTPS, y abre el puerto 443. Por túnel SSH (10A) no se abre ningún puerto.

### Particularidades de CentOS Stream 9

La guía ya las tiene en cuenta. Conviene conocerlas porque explican la mayoría de los errores:

| Qué | Consecuencia en la guía |
|---|---|
| **SELinux** está activo (modo `enforcing`). Comprobar con `getenforce` | Los servicios de ISO Trace corren sin restricciones de SELinux. **nginx sí está restringido**: el paso 10B le da permiso para llegar a la API y etiqueta la web y el certificado. No desactivar SELinux: si algo falla, ver [Problemas frecuentes](#problemas-frecuentes) |
| `sudo` no busca programas en `/usr/local/bin` (`secure_path`) | `uv` se instala ahí, así que con `sudo` se escribe la ruta completa: `/usr/local/bin/uv` |
| Las carpetas personales son privadas (permisos 700) | El usuario `isotrace` no puede entrar a la tuya. Los comandos usan rutas completas. Si alguno con `sudo -u isotrace` dice `Permission denied` o `could not change directory`, hacer `cd /tmp` y repetirlo |
| El firewall es **firewalld**, activo y con SSH permitido | No hay que tocarlo salvo en el paso 10B (`firewall-cmd`) |
| nginx lee los sitios de `/etc/nginx/conf.d/` y no arranca solo al instalarlo | El paso 10B copia ahí la plantilla y lo activa con `systemctl enable --now nginx` |
| Los certificados van en `/etc/pki/tls/certs` y `/etc/pki/tls/private` | Son las rutas de la plantilla de nginx |
| Una instalación mínima no trae `nano`, `rsync`, `tar` ni `sqlite3` | El paso 1 los instala |

## Resumen de los pasos

| Paso | Qué se hace | Se hace… |
|---|---|---|
| 0 | *Solo si el servidor sale a internet por un proxy:* configurarlo | una vez |
| 1 | Instalar `git`, `sqlite3` y `uv` | una vez |
| 2 | Crear el usuario `isotrace` y las carpetas | una vez |
| 3 | Bajar el código de GitHub | una vez |
| 4 | Instalar Python y las dependencias | una vez (y en cada actualización, con `update.sh`) |
| 5 | Crear el `.env` desde la plantilla | una vez |
| 6 | Copiar los documentos y hacer la primera carga | una vez |
| 7 | Instalar el servicio MCP | una vez |
| 8 | Verificar | una vez |
| 9 | Conectar el chatbot | una vez |
| 10 | *Opcional:* usar la interfaz web: por túnel SSH, sin nginx (10A), o publicada con nginx (10B) | una vez, si hace falta |
| 11 | ***Solo producción:*** ingesta y reintento programados, respaldo diario | una vez, al pasar a producción |
| — | Operación diaria: actualizar, ingerir, ver logs | cuando haga falta |

---

## Las carpetas

La misma convención sirve para todas las aplicaciones del servidor (el chatbot usaría `/opt/chatbot-rag` y `/var/lib/chatbot-rag`):

| Carpeta | Qué guarda | ¿Se respalda? |
|---|---|---|
| `/opt/iso-trace/app` | El código: un clon de Git. Se puede borrar y volver a clonar | No hace falta |
| `/opt/iso-trace/app/.env` | La configuración y el token | Sí, aparte (tiene el token) |
| `/var/lib/iso-trace` | Los datos: `iso.db`, `catalog/` (CSV editables), `logs/` | **Sí** en producción (respaldo diario, paso 11). En desarrollo, a mano si hace falta |
| `/srv/iso-trace/documents` | Los documentos de entrada, una carpeta por norma | Ya existen en su origen |
| `/var/backups/iso-trace` | *Solo producción:* los respaldos diarios (14 días). En desarrollo queda vacía | Copiarlos fuera del servidor |
| `/var/www/iso-trace` | *Solo con el paso 10B:* la web compilada que entrega nginx | No: se regenera desde el código |

Todo corre con un **usuario de sistema propio, `isotrace`**, que no puede iniciar sesión y solo puede escribir en `/var/lib/iso-trace`.

El mapa completo, archivo por archivo (configuración, servicios, nginx, claves de GitHub, proxy), y desde dónde traer una versión nueva de Git, está en [ubicaciones-servidor.md](ubicaciones-servidor.md).

---

## Las plantillas de `deploy/`

Son archivos que ya vienen en el repositorio, listos para copiar al servidor. No se ejecutan en tu PC.

### Qué es systemd

En Linux, **systemd** es el sistema que arranca y vigila los programas que corren en segundo plano. Se le explica qué hacer con archivos de texto:

- Un **`.service`** describe un programa: qué comando ejecutar, con qué usuario y qué hacer si falla. Equivale a un servicio de Windows.
- Un **`.timer`** dice **cuándo** ejecutar un `.service`. Equivale a una tarea del Programador de tareas de Windows. Cada timer dispara el servicio de su mismo nombre (`iso-trace-ingest.timer` → `iso-trace-ingest.service`).

Para que systemd los use, se copian a `/etc/systemd/system/` y se **activan** (`systemctl enable --now …`). Desde ese momento arrancan solos con el servidor.

### Qué es cada archivo

| Archivo | Para qué | Adónde se copia | ¿Hay que editarlo? | Paso |
|---|---|---|---|---|
| `deploy/env.production.example` | La configuración del servidor: dónde están la base, los documentos, el catálogo y los logs, y el token del MCP | `/opt/iso-trace/app/.env` | **Sí:** pegar el token. El resto ya está listo | 5 |
| `deploy/systemd/iso-trace-mcp.service` | Mantiene corriendo el servidor MCP | `/etc/systemd/system/` | No | 7 |
| `deploy/systemd/iso-trace-api.service` | *Opcional:* corre la API que usa la web | `/etc/systemd/system/` | No | 7 (se copia) y 10 (se activa) |
| `deploy/systemd/iso-trace-web.service` | *Opcional, solo túnel SSH:* mantiene corriendo la web en `127.0.0.1:4173` | `/etc/systemd/system/` | No | 10A |
| `deploy/nginx/iso-trace.conf` | *Opcional:* nginx, el servidor web que publica la web y la API por HTTPS | `/etc/nginx/conf.d/` | **Sí:** nombre del servidor, certificado y quién puede entrar (marcados `<<< CAMBIAR`) | 10B |
| `deploy/systemd/iso-trace-ingest.service` | *Solo producción:* ejecuta una ingesta incremental | `/etc/systemd/system/` | Solo si los documentos están en una carpeta compartida montada (descomentar `RequiresMountsFor` en la copia) | 11 |
| `deploy/systemd/iso-trace-ingest.timer` | *Solo producción:* dispara la ingesta los domingos a las 01:00 | `/etc/systemd/system/` | Solo para cambiar el día u hora (`OnCalendar`) | 11 |
| `deploy/systemd/iso-trace-retry.service` | *Solo producción:* reintenta los documentos fallidos | `/etc/systemd/system/` | Igual que el de ingesta | 11 |
| `deploy/systemd/iso-trace-retry.timer` | *Solo producción:* dispara el reintento los domingos a las 03:00 | `/etc/systemd/system/` | Solo para cambiar el día u hora | 11 |
| `deploy/systemd/iso-trace-backup.service` | *Solo producción:* ejecuta el respaldo (`deploy/backup.sh`) | `/etc/systemd/system/` | No | 11 |
| `deploy/systemd/iso-trace-backup.timer` | *Solo producción:* dispara el respaldo a las 02:30 | `/etc/systemd/system/` | Solo para cambiar la hora | 11 |
| `deploy/backup.sh` | El script de respaldo (lo ejecuta el timer; en desarrollo, a mano si hace falta) | No se copia: se usa desde el clon | No | 11 |
| `deploy/update.sh` | Actualiza todo a la última versión de Git (también la web, si está instalada) | No se copia: se ejecuta desde el clon | No | Operación |

Cada archivo tiene al principio un comentario con lo mismo: qué hace, dónde va, cómo activarlo y qué se puede cambiar.

Las plantillas suponen el usuario `isotrace` y las carpetas de arriba. Si usás otras, hay que cambiarlas en todas las copias de `/etc/systemd/system/` (`User=`, `WorkingDirectory=`, `ExecStart=`, `ReadWritePaths=`). Las ediciones se hacen siempre en las **copias**, nunca en el clon de `/opt/iso-trace/app`: así `update.sh` puede seguir trayendo cambios de Git sin conflictos.

---

## Paso 0. Proxy (solo si el servidor sale a internet por un proxy)

**Para qué:** la instalación y cada actualización bajan programas de internet: `uv` y Python desde GitHub, las dependencias desde PyPI, la web desde npm y el código desde GitHub. Si el servidor no tiene salida directa, todo eso pasa por el proxy de la organización. Los servicios de ISO Trace no usan internet: el proxy solo hace falta para instalar y actualizar.

**Cómo saber si hace falta:** `curl -sSI --max-time 15 https://github.com | head -1`. Si muestra `HTTP/2 200`, no hace falta: saltar al paso 1. Si da `Connection timed out`, pedirle a infraestructura la dirección del proxy (por ejemplo `http://proxy.empresa.local:3128`). Puede que ya figure en `/etc/dnf/dnf.conf` (línea `proxy=`).

En los comandos de abajo, reemplazar `proxy.empresa.local:3128` por la dirección real.

1. **Probar el proxy** antes de configurar nada:

   ```bash
   curl -x http://proxy.empresa.local:3128 -sSI --max-time 15 https://github.com | head -1    # HTTP/2 200
   ```

2. **Para todas las sesiones del servidor:**

   ```bash
   sudo tee /etc/profile.d/proxy.sh > /dev/null <<'EOF'
   export http_proxy=http://proxy.empresa.local:3128
   export https_proxy=$http_proxy
   # Lo que NO pasa por el proxy: el propio servidor (MCP, API) y la red interna
   export no_proxy=localhost,127.0.0.1,::1
   export HTTP_PROXY=$http_proxy HTTPS_PROXY=$https_proxy NO_PROXY=$no_proxy
   EOF
   source /etc/profile.d/proxy.sh
   ```

   `no_proxy` es importante: sin `127.0.0.1`, las pruebas del MCP (`iso-trace mcp check --remote`, `curl http://127.0.0.1:8765/…`) irían al proxy y fallarían. Si hay servidores internos a los que se accede por nombre, agregar su dominio con un punto adelante (`,.empresa.local`).

3. **Para `sudo`**, que en CentOS descarta estas variables. Se prueba el archivo antes de instalarlo, porque un error en la configuración de `sudo` lo deja inutilizable:

   ```bash
   echo 'Defaults env_keep += "http_proxy https_proxy no_proxy HTTP_PROXY HTTPS_PROXY NO_PROXY"' > /tmp/proxy-sudoers
   sudo visudo -cf /tmp/proxy-sudoers && sudo install -m 440 /tmp/proxy-sudoers /etc/sudoers.d/proxy
   rm /tmp/proxy-sudoers
   ```

4. **Para `dnf`**, solo si `sudo dnf makecache` falla por timeout:

   ```bash
   echo 'proxy=http://proxy.empresa.local:3128' | sudo tee -a /etc/dnf/dnf.conf
   ```

5. **`ncat`**, para que `git` llegue a GitHub por SSH a través del proxy (se configura en el paso 3):

   ```bash
   sudo dnf install -y nmap-ncat
   ```

**Comprobar** (en una sesión nueva, o después del `source`):

```bash
curl -sSI --max-time 15 https://github.com | head -1          # HTTP/2 200
sudo curl -sSI --max-time 15 https://github.com | head -1     # HTTP/2 200 (sudo usa el proxy)
curl -s -o /dev/null -w '%{http_code}\n' --max-time 15 https://pypi.org/simple/   # 200
```

> **Proxy con usuario y contraseña:** se escribe `http://usuario:contraseña@proxy.empresa.local:3128` (los caracteres especiales de la contraseña, codificados: `@` → `%40`, `:` → `%3A`), y en `ncat` (paso 3) se agrega `--proxy-auth usuario:contraseña`. `/etc/profile.d/proxy.sh` lo pueden leer todos los usuarios del servidor: conviene pedirle a infraestructura que habilite el servidor por IP, sin contraseña.

## Paso 1. Instalar los programas necesarios

**Para qué:** `git` baja el código; `sqlite` (el comando `sqlite3`) y `tar` los usa el respaldo; `uv` instala Python 3.13 y las dependencias exactas del proyecto, sin tocar el Python 3.9 del sistema (que CentOS necesita para `dnf`).

```bash
sudo dnf install -y git curl sqlite rsync tar nano

# uv: primero se baja el instalador y después se ejecuta, así se ven los errores de cada parte
curl -LsSf https://astral.sh/uv/install.sh -o /tmp/uv-install.sh
sudo env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh /tmp/uv-install.sh
rm /tmp/uv-install.sh

# Solo si los documentos van a quedar en una carpeta compartida de Windows (paso 6, opción B):
sudo dnf install -y cifs-utils
```

**Comprobar:** `/usr/local/bin/uv --version` y `sqlite3 --version` muestran una versión.

Si `/usr/local/bin/uv` no existe, instalarlo directamente desde la versión publicada en GitHub (para servidores `x86_64`, que es lo que muestra `uname -m`; en `aarch64`, cambiar `x86_64` por `aarch64` en la URL):

```bash
curl -LsSf https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-unknown-linux-gnu.tar.gz \
  | sudo tar -xz -C /usr/local/bin --strip-components=1
```

## Paso 2. Crear el usuario y las carpetas

**Para qué:** que ISO Trace corra con un usuario propio, sin permisos sobre el resto del servidor.

```bash
sudo useradd --system --create-home --home-dir /opt/iso-trace --shell /usr/sbin/nologin isotrace
sudo mkdir -p /var/lib/iso-trace/catalog /var/lib/iso-trace/logs \
              /srv/iso-trace/documents /var/backups/iso-trace
sudo chown -R isotrace:isotrace /var/lib/iso-trace /srv/iso-trace /var/backups/iso-trace
sudo chmod 750 /var/lib/iso-trace /var/backups/iso-trace
```

**Comprobar:** `id isotrace` muestra el usuario; `ls -ld /var/lib/iso-trace` muestra `isotrace isotrace`; `ls -Zd /opt/iso-trace` muestra la etiqueta de SELinux `usr_t` (si muestra otra, `sudo restorecon -R /opt/iso-trace`).

## Paso 3. Bajar el código de GitHub

**Para qué:** tener el código en `/opt/iso-trace/app`. Como el repositorio es privado, el servidor usa una **deploy key**: una clave que solo puede **leer** este repositorio.

1. Crear la clave del usuario `isotrace` y mostrar la parte pública:

   ```bash
   sudo -u isotrace mkdir -p -m 700 /opt/iso-trace/.ssh
   sudo -u isotrace ssh-keygen -t ed25519 -N "" -C "iso-trace servidor" -f /opt/iso-trace/.ssh/id_ed25519
   sudo cat /opt/iso-trace/.ssh/id_ed25519.pub
   ```

2. En GitHub: repositorio → **Settings → Deploy keys → Add deploy key**. Pegar la línea que mostró el comando anterior, ponerle un nombre (por ejemplo «servidor ISO Trace») y **no** marcar *Allow write access*.

   **Solo con proxy (paso 0):** SSH no usa las variables del proxy. Este archivo le indica que llegue a GitHub por el puerto 443 (`ssh.github.com`, el mismo servicio) a través del proxy:

   ```bash
   sudo -u isotrace tee /opt/iso-trace/.ssh/config > /dev/null <<'EOF'
   Host github.com
       HostName ssh.github.com
       Port 443
       ProxyCommand /usr/bin/ncat --proxy proxy.empresa.local:3128 --proxy-type http %h %p
   EOF
   sudo chmod 600 /opt/iso-trace/.ssh/config
   sudo -u isotrace ssh -T git@github.com      # responder "yes"; debe decir "successfully authenticated"
   ```

   Si `ssh -T` da timeout, el proxy no deja pasar SSH. Pedirle a infraestructura que permita `ssh.github.com:443`.

   Si `ssh -T` da `kex_exchange_identification: Connection closed by remote host` y `Connection closed by UNKNOWN port 65535`, el proxy acepta la conexión pero la corta porque no es HTTPS (pasa con proxies que inspeccionan el tráfico). Para confirmarlo: `timeout 15 ncat --proxy proxy.empresa.local:3128 --proxy-type http ssh.github.com 443 </dev/null` debería mostrar `SSH-2.0-…`; si no muestra nada, es eso. En ese caso, usar la **alternativa por HTTPS** que está al final de este paso, en lugar de la deploy key.

3. Clonar (la primera vez pregunta si confía en `github.com`: responder `yes`). El `cd /tmp` es porque `isotrace` no puede entrar a tu carpeta personal:

   ```bash
   cd /tmp
   sudo -u isotrace git clone git@github.com:nikojim/iso-trazabilidad.git /opt/iso-trace/app
   ```

**Comprobar:** `ls /opt/iso-trace/app` muestra `README.md`, `backend`, `deploy`…

### Alternativa: HTTPS con token (si el proxy corta SSH)

**Cuándo:** el proxy no deja pasar SSH (ver el punto 2) y no hay excepción posible. Por HTTPS, git sale por el proxy igual que `curl`. En lugar de la deploy key se usa un **token de solo lectura** para este repositorio.

1. En GitHub: tu usuario → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**. Elegir *Only select repositories* → `iso-trazabilidad`, permiso **Contents: Read-only** y una fecha de vencimiento. Anotar la fecha: cuando venza hay que renovarlo (ver abajo).

2. Configurar git para el usuario `isotrace` (reemplazar `TOKEN` por el token generado; la línea del proxy va solo con el paso 0, y con la dirección real). El `-H` hace que la configuración quede en `/opt/iso-trace/.gitconfig` y no en tu carpeta personal; el proxy queda en la configuración de git para no depender de que `sudo` conserve las variables de entorno:

   ```bash
   sudo mv /opt/iso-trace/.ssh/config /opt/iso-trace/.ssh/config.off 2>/dev/null   # si se había creado en el punto 2
   sudo -H -u isotrace git config --global http.proxy http://proxy.empresa.local:3128
   sudo -H -u isotrace git config --global credential.helper store
   sudo -H -u isotrace sh -c 'umask 077; echo "https://x-access-token:TOKEN@github.com" > /opt/iso-trace/.git-credentials'
   ```

3. Probar y clonar:

   ```bash
   cd /tmp
   sudo -H -u isotrace git ls-remote https://github.com/nikojim/iso-trazabilidad.git   # lista las ramas
   sudo rm -rf /opt/iso-trace/app      # solo si quedó una carpeta de un intento anterior
   sudo -H -u isotrace git clone https://github.com/nikojim/iso-trazabilidad.git /opt/iso-trace/app
   ```

   Si el clon ya existía por SSH, en lugar de clonar: `sudo -H -u isotrace git -C /opt/iso-trace/app remote set-url origin https://github.com/nikojim/iso-trazabilidad.git`.

   Si `git ls-remote` se queda esperando, ver qué hace con `sudo -H -u isotrace env GIT_CURL_VERBOSE=1 git ls-remote https://github.com/nikojim/iso-trazabilidad.git 2>&1 | grep -iE 'proxy|connect|HTTP/|error'`: debe aparecer un `CONNECT github.com:443` hacia el proxy y luego `HTTP/… 200`.

`deploy/update.sh` no cambia: trae el código desde `origin`, sea SSH o HTTPS.

**Renovar el token** cuando vence (`update.sh` falla con `Authentication failed`): generar uno nuevo en GitHub (punto 1) y repetir la última línea del punto 2 con el token nuevo.

## Paso 4. Instalar Python y las dependencias

**Para qué:** crear `/opt/iso-trace/app/.venv` con Python 3.13 y las versiones exactas de `uv.lock`.

```bash
sudo -u isotrace -H /usr/local/bin/uv python install 3.13
sudo -u isotrace -H /usr/local/bin/uv --directory /opt/iso-trace/app sync --frozen --no-dev
```

Python 3.13 queda dentro de `/opt/iso-trace` (no se instala ningún paquete del sistema), así que no interfiere con el Python 3.9 de CentOS.

**Atajo para el resto de la guía.** El comando `iso-trace` siempre se ejecuta como el usuario `isotrace`. Para no escribir la ruta completa cada vez, agregar este alias a tu usuario:

```bash
echo "alias iso-trace='sudo -u isotrace /opt/iso-trace/app/.venv/bin/iso-trace'" >> ~/.bashrc
source ~/.bashrc
```

**Comprobar:** `iso-trace --help` muestra la lista de comandos.

## Paso 5. Crear la configuración (`.env`)

**Para qué:** decirle a ISO Trace dónde están la base, los documentos, el catálogo y los logs, y fijar el token que el chatbot va a usar. ISO Trace lee siempre `/opt/iso-trace/app/.env`.

1. Copiar la plantilla y protegerla (solo `isotrace` puede leerla):

   ```bash
   sudo -u isotrace cp /opt/iso-trace/app/deploy/env.production.example /opt/iso-trace/app/.env
   sudo chmod 600 /opt/iso-trace/app/.env
   ```

2. Generar un token **nuevo** (no reutilizar el de tu PC):

   ```bash
   sudo -u isotrace /opt/iso-trace/app/.venv/bin/python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

3. Abrir el archivo y pegar el token en `ISO_MCP_TOKEN=`:

   ```bash
   sudo -u isotrace nano /opt/iso-trace/app/.env        # guardar: Ctrl+O, Enter · salir: Ctrl+X
   ```

El resto de los valores ya apunta a las carpetas del paso 2. No hay que cambiarlos.

El token no se envía por chat ni por correo: en el paso 9 se copia, dentro del mismo servidor, al `.env` del chatbot.

**Comprobar:** `sudo grep -c '^ISO_MCP_TOKEN=.\+' /opt/iso-trace/app/.env` responde `1`.

## Paso 6. Copiar los documentos y hacer la primera carga

**Para qué:** que ISO Trace tenga los documentos y arme la base, el catálogo y el grafo.

### 6.1 Los documentos

Respetar la estructura: **cada carpeta de primer nivel es una norma**.

```text
/srv/iso-trace/documents/
  SGSI ISO 27001/
  SGSA ISO 20000/
```

**Opción A: copiarlos** (lo más simple). Desde tu PC con Windows, en PowerShell:

```powershell
scp -r "C:\ruta\a\los\documentos\*" usuario@servidor:/tmp/iso-docs/
```

(o con WinSCP a la misma carpeta). Después, en el servidor:

```bash
sudo rsync -a /tmp/iso-docs/ /srv/iso-trace/documents/
sudo chown -R isotrace:isotrace /srv/iso-trace/documents
rm -rf /tmp/iso-docs
```

Para incorporar cambios más adelante se repite la copia. En producción, la ingesta programada (paso 11) los detecta sola; en desarrollo, correr `iso-trace ingest --incremental -v`.

**Opción B: leerlos de una carpeta compartida de Windows** (siempre al día, sin copiar). Se monta la carpeta en modo solo lectura:

1. Guardar las credenciales en un archivo que solo root puede leer:

   ```bash
   sudo tee /etc/iso-trace-smb.cred > /dev/null <<'EOF'
   username=usuario_de_red
   password=contraseña
   domain=DOMINIO
   EOF
   sudo chmod 600 /etc/iso-trace-smb.cred
   ```

2. Agregar esta línea a `/etc/fstab` (cambiar `//servidor/Documentos ISO` por la ruta real; los espacios se escriben `\040`):

   ```text
   //servidor/Documentos\040ISO  /srv/iso-trace/documents  cifs  ro,credentials=/etc/iso-trace-smb.cred,uid=isotrace,gid=isotrace,iocharset=utf8,_netdev  0  0
   ```

3. Montarla: `sudo mount -a`, y comprobar con `ls /srv/iso-trace/documents`.

4. *Solo producción:* en el paso 11.1 se ajustan los servicios de ingesta programada para que no corran si el montaje no está disponible.

> La **base** nunca va en una carpeta de red: SQLite necesita un disco local. Solo los documentos pueden estar montados.

### 6.2 El catálogo (si lo editaste a mano)

Si en tu PC agregaste nombres o alias en `data/catalog/*.csv` o en `exclusiones.txt`, copiarlos a `/var/lib/iso-trace/catalog/` de la misma forma que los documentos, y después:

```bash
sudo chown -R isotrace:isotrace /var/lib/iso-trace/catalog
```

Si no, se genera solo en la primera carga.

### 6.3 Primera carga

`iso-trace` es el alias del paso 4: ejecuta `/opt/iso-trace/app/.venv/bin/iso-trace` como `isotrace`, así que usa el entorno virtual sin activarlo. Si `iso-trace --help` responde `command not found`, falta el alias (paso 4) o abriste una sesión nueva sin cargarlo (`source ~/.bashrc`).

```bash
iso-trace db init          # crea la base
iso-trace ingest -v        # procesa todos los documentos (puede tardar unos minutos)
iso-trace graph list       # documentos y referencias por norma
iso-trace validate         # incidencias
```

**Comprobar:** `ingest` termina con `nuevos N` y `graph list` muestra las normas con sus totales, como en tu PC.

## Paso 7. Instalar el servicio MCP

**Para qué:** que el MCP quede corriendo siempre, también después de reiniciar el servidor (ver [Las plantillas](#las-plantillas-de-deploy)). Este paso es igual en desarrollo y en producción: la ingesta programada y el respaldo se instalan aparte, en el [paso 11](#paso-11-solo-producción-ingesta-programada-y-respaldos).

1. Copiar las plantillas a la carpeta de systemd y avisarle que hay archivos nuevos:

   ```bash
   sudo cp /opt/iso-trace/app/deploy/systemd/iso-trace-mcp.service \
           /opt/iso-trace/app/deploy/systemd/iso-trace-api.service /etc/systemd/system/
   sudo systemctl daemon-reload
   ```

   `iso-trace-api.service` se copia pero no se activa: solo se usa en el paso 10.

2. Activar el servidor MCP (`--now` además lo arranca ya):

   ```bash
   sudo systemctl enable --now iso-trace-mcp
   ```

**Comprobar:**

```bash
systemctl status iso-trace-mcp --no-pager     # debe decir "active (running)"
systemctl list-timers 'iso-trace*'            # en desarrollo, ninguno (los timers son del paso 11)
```

## Paso 8. Verificar

```bash
# Las 4 tools del MCP por HTTP, con el token del .env: todas deben dar "ok"
iso-trace mcp check --remote

# Sin token el MCP debe rechazar el pedido: responde 401
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8765/mcp

# Una ingesta a mano y su resultado (no debe procesar nada nuevo: todo quedó cargado en el paso 6)
iso-trace ingest --incremental -v
iso-trace runs list
```

La ingesta programada y el respaldo se verifican en el paso 11, solo en producción.

**Firewall:** no hay que abrir ningún puerto. El MCP solo escucha en `127.0.0.1`, así que no es accesible desde la red. firewalld ya permite SSH (`sudo firewall-cmd --list-services` muestra `ssh`).

**SELinux:** `sudo ausearch -m avc -ts today` muestra lo que SELinux rechazó hoy. No debe aparecer nada de `iso-trace`, `python` ni `/opt/iso-trace`. Si aparece, ver [Problemas frecuentes](#problemas-frecuentes).

## Paso 9. Conectar el chatbot

El chatbot corre en el mismo servidor, en `/opt/chatbot-rag/app`, con **su propio usuario** (por ejemplo `chatbot`). Ese usuario no debe poder leer el `.env` de ISO Trace: por eso el token se copia.

1. **En el `.env` del chatbot** (permisos 600, dueño el usuario del chatbot):

   ```dotenv
   ISO_MCP_URL=http://127.0.0.1:8765/mcp
   ISO_MCP_TOKEN=<el mismo valor que ISO_MCP_TOKEN de /opt/iso-trace/app/.env>
   ```

   Para ver el token: `sudo grep ^ISO_MCP_TOKEN= /opt/iso-trace/app/.env`. La URL tiene que usar `127.0.0.1` o `localhost`: con la IP o el nombre del servidor el MCP responde 421. Si el chatbot usa el proxy para llegar al LLM (variables `HTTPS_PROXY` en su servicio), su `NO_PROXY` tiene que incluir `127.0.0.1,localhost`: si no, los pedidos al MCP van al proxy y fallan.

2. **En el servicio systemd del chatbot**, para que arranque después del MCP:

   ```ini
   [Unit]
   After=network.target iso-trace-mcp.service
   Wants=iso-trace-mcp.service
   ```

   Es `Wants` y no `Requires` a propósito: si el MCP se reinicia (por ejemplo durante `update.sh`), el chatbot sigue andando con el RAG y avisa que no pudo consultar las relaciones.

3. **Probar desde el usuario del chatbot:**

   ```bash
   sudo -u chatbot curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8765/mcp   # 401
   ```

   Después, el chequeo de arranque del propio chatbot debe listar las 4 tools.

4. **Probar el LLM con las tools**, antes o después de conectar el chatbot: [prueba-mcp-llm.md](prueba-mcp-llm.md) comprueba que el LLM local elige y llama bien las tools de ISO Trace.

El resto de la integración (cliente MCP, prompt, preguntas de evaluación) está en [integracion-chatbot-mcp.md](integracion-chatbot-mcp.md).

---

## Paso 10 (opcional). Usar la interfaz web desde el navegador

**Para qué:** usar la interfaz web (búsqueda, detalle, impacto, grafo, calidad) desde un navegador, sin instalar ISO Trace en la PC. No cambia nada de lo instalado en los pasos 1 a 9. Hay dos formas:

| | **A. Túnel SSH** (sin nginx) | **B. nginx** |
|---|---|---|
| Quién la usa | Quien tenga usuario SSH en el servidor | Cualquiera de la red permitida, solo con el navegador |
| Qué se instala | Node.js | Node.js, nginx y un certificado HTTPS |
| Puertos que se abren | Ninguno: todo viaja dentro de la conexión SSH | 443 (y 80) |
| Cuándo está disponible | La web queda siempre levantada en el servidor; desde tu PC, mientras tengas abierta una conexión SSH | Siempre |

Si la web la usás vos (o el equipo técnico), alcanza con la **opción A**. La B es para que la usen otras personas.

### 10A. Por túnel SSH, sin nginx

La web y la API quedan siempre corriendo en el servidor, como servicios, pero escuchando solo en `127.0.0.1`: desde la red no se ven. Para usarlas, un túnel SSH las trae a tu PC: el navegador entra a `http://localhost:4173` y SSH lleva cada pedido al servidor, cifrado. No hay que levantar nada a mano: solo conectarse.

```text
PC: navegador → localhost:4173 ══ túnel SSH (puerto 22) ══► servidor: 127.0.0.1:4173  iso-trace-web (vite preview)
                                                                        └─ /api/ → 127.0.0.1:8000  iso-trace-api
```

`iso-trace-web` corre `vite preview`, el servidor de Vite (la herramienta con que se compila la web): entrega los archivos compilados y deriva `/api/…` a la API, como haría nginx. Alcanza para uno o pocos usuarios a la vez; no sirve para publicar la web a otras personas.

#### 10A.1 Instalar Node.js y compilar la web (una vez)

```bash
sudo dnf module enable -y nodejs:22
sudo dnf install -y nodejs npm
cd /tmp
sudo -u isotrace -H npm --prefix /opt/iso-trace/app/frontend ci --no-audit --no-fund
sudo -u isotrace -H npm --prefix /opt/iso-trace/app/frontend run build
```

**Comprobar:** `node --version` muestra v22 o superior (si `dnf` no encuentra el módulo `nodejs:22`, ver [10.1](#101-instalar-nodejs-y-nginx)) y `ls /opt/iso-trace/app/frontend/dist` muestra `index.html` y `assets`.

#### 10A.2 Dejar la web y la API siempre levantadas (una vez)

`iso-trace-api.service` ya se copió en el paso 7; falta copiar el de la web y activar los dos (`enable --now`: arrancan ya y también cada vez que arranca el servidor):

```bash
sudo cp /opt/iso-trace/app/deploy/systemd/iso-trace-web.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now iso-trace-api iso-trace-web
```

**Comprobar** (en el servidor):

```bash
systemctl status iso-trace-api iso-trace-web --no-pager                       # los dos "active (running)"
curl -s http://127.0.0.1:8000/api/health                                       # "status":"ok"
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:4173/api/health      # 200: la web llega a la API
```

Si alguno falla: `journalctl -u iso-trace-api -n 50` o `journalctl -u iso-trace-web -n 50`.

#### 10A.3 Conectarte desde tu PC (cada vez)

Lo único que hace falta es una conexión SSH con el túnel. Lo más cómodo es dejarlo configurado una vez en tu PC, así cualquier conexión al servidor trae la web.

1. **Una vez:** crear (o ampliar) el archivo `C:\Users\<tu_usuario_de_Windows>\.ssh\config` en tu PC con:

   ```text
   Host iso-trace
       HostName nombre-del-servidor
       User tu_usuario
       LocalForward 4173 127.0.0.1:4173
       ServerAliveInterval 60
   ```

   `LocalForward 4173 127.0.0.1:4173` significa: lo que llegue al puerto 4173 de esta PC, llevarlo al `127.0.0.1:4173` del servidor. `ServerAliveInterval` evita que la conexión se corte si queda un rato sin uso.

2. **Cada vez que quieras usar la web**, en PowerShell (Windows 10 y 11 ya traen `ssh`):

   ```powershell
   ssh -N iso-trace
   ```

   `-N` abre solo el túnel, sin consola: la ventana queda «colgada» y así tiene que quedar. Para cortar, `Ctrl+C` o cerrar la ventana. Si además querés trabajar en el servidor, conectate sin `-N` (`ssh iso-trace`): esa sesión también trae el túnel.

3. En el navegador de tu PC, abrir **http://localhost:4173**.

Sin el archivo `config`, el equivalente es `ssh -N -L 4173:127.0.0.1:4173 tu_usuario@nombre-del-servidor`. Con PuTTY: *Connection → SSH → Tunnels*, *Source port* `4173`, *Destination* `127.0.0.1:4173`, *Add*, y guardar la sesión para no repetirlo.

Si abrís una segunda conexión mientras la primera sigue abierta, `ssh` avisa `bind [127.0.0.1]:4173: Address already in use`. Es inofensivo: la web sigue andando por la primera.

#### 10A.4 Después de actualizar

`update.sh` recompila la web cuando encuentra `frontend/dist` y reinicia `iso-trace-api` e `iso-trace-web`: no hay que hacer nada más. Si actualizaste a mano con `git pull`, recompilar con los dos comandos `npm` de 10A.1 y `sudo systemctl restart iso-trace-api iso-trace-web` (para que tomen la versión nueva).

### 10B. Publicar con nginx

**Para qué:** que otras personas usen la interfaz web desde su navegador, sin instalar nada ni tener usuario en el servidor.

#### Qué es nginx y por qué hace falta

La interfaz web son archivos HTML y JavaScript que se generan con `npm run build`. Ningún programa de ISO Trace los entrega al navegador, y la API (que la web usa para pedir los datos) escucha solo dentro del servidor y no tiene usuario ni contraseña. **nginx** es el servidor web que se pone delante y resuelve todo eso:

1. **Entrega la web** (`/var/www/iso-trace`) cuando alguien entra a `https://iso-trace.tu-dominio`.
2. **Deriva los pedidos `/api/…`** a la API, que sigue escuchando solo en `127.0.0.1:8000`.
3. **Cifra la conexión** con HTTPS.
4. **Controla quién entra:** por red o IP y, si se quiere, con usuario y contraseña.

```text
navegador ──HTTPS :443──► nginx ─┬─ /       → /var/www/iso-trace (web compilada)
                                 └─ /api/   → 127.0.0.1:8000  iso-trace-api
chatbot (mismo servidor) ──────────────────► 127.0.0.1:8765  iso-trace-mcp   (no pasa por nginx)
```

#### 10.1 Instalar Node.js y nginx

Node.js solo se usa para compilar la web; nginx queda corriendo. Los dos vienen en los repositorios de CentOS; Node.js 22 se elige como «módulo»:

```bash
sudo dnf module enable -y nodejs:22
sudo dnf install -y nodejs npm nginx
sudo mkdir -p /var/www/iso-trace
sudo restorecon -R /var/www      # etiqueta de SELinux para que nginx pueda leer la web
```

`restorecon` es necesario porque `/var/www` no existe en CentOS hasta este paso, y una carpeta creada con `mkdir` hereda la etiqueta de SELinux de `/var`. Con esa etiqueta, nginx no puede leerla y responde 403.

**Comprobar:** `node --version` muestra v22 o superior (Vite pide 20.19 o más); `ls -Zd /var/www/iso-trace` muestra `httpd_sys_content_t`. Si `dnf module enable` dice que no existe el módulo `nodejs:22`, ver los disponibles con `dnf module list nodejs` y usar `nodejs:20`.

#### 10.2 Compilar la web

```bash
sudo -u isotrace -H npm --prefix /opt/iso-trace/app/frontend ci --no-audit --no-fund
sudo -u isotrace -H npm --prefix /opt/iso-trace/app/frontend run build
sudo rsync -a --delete /opt/iso-trace/app/frontend/dist/ /var/www/iso-trace/
sudo restorecon -R /var/www/iso-trace
```

**Comprobar:** `sudo ls -Z /var/www/iso-trace` muestra `index.html` y `assets/`, con `httpd_sys_content_t`.

#### 10.3 Activar la API

La plantilla ya se copió en el paso 7. Falta activarla:

```bash
sudo systemctl enable --now iso-trace-api
curl -s http://127.0.0.1:8000/api/health      # debe responder "status":"ok"
```

Desde este momento, `update.sh` también recompila la web y reinicia la API en cada actualización.

#### 10.4 Conseguir el certificado HTTPS

Elegir una opción:

- **Certificado de la organización** (lo más común en una red interna): pedirle al área de infraestructura un certificado para el nombre elegido (por ejemplo `iso-trace.empresa.local`) y copiarlo:

  ```bash
  sudo cp iso-trace.crt /etc/pki/tls/certs/iso-trace.crt
  sudo cp iso-trace.key /etc/pki/tls/private/iso-trace.key
  sudo chmod 600 /etc/pki/tls/private/iso-trace.key
  sudo restorecon /etc/pki/tls/certs/iso-trace.crt /etc/pki/tls/private/iso-trace.key
  ```

  Usar `cp` y no `mv`: un archivo movido conserva la etiqueta de SELinux de su carpeta de origen y nginx no puede leerlo (`restorecon` lo corrige en cualquier caso).

- **Let's Encrypt** (gratis y automático): solo si el nombre es público en internet y el puerto 80 es accesible desde afuera. `certbot` está en EPEL, el repositorio de paquetes adicionales de Fedora para CentOS. Se hace después de 10.5, y `certbot` ajusta solo las líneas del certificado:

  ```bash
  sudo dnf config-manager --set-enabled crb
  sudo dnf install -y epel-release epel-next-release
  sudo dnf install -y certbot python3-certbot-nginx
  sudo certbot --nginx -d iso-trace.tu-dominio.com
  sudo systemctl enable --now certbot-renew.timer     # renovación automática
  ```

- **Para probar** (el navegador va a mostrar una advertencia):

  ```bash
  sudo openssl req -x509 -nodes -days 365 -newkey rsa:2048 -subj "/CN=iso-trace" \
    -keyout /etc/pki/tls/private/iso-trace.key -out /etc/pki/tls/certs/iso-trace.crt
  ```

#### 10.5 Configurar nginx

1. Copiar la plantilla y editar la copia:

   ```bash
   sudo cp /opt/iso-trace/app/deploy/nginx/iso-trace.conf /etc/nginx/conf.d/
   sudo nano /etc/nginx/conf.d/iso-trace.conf
   ```

   Cambiar las líneas marcadas `<<< CAMBIAR`:

   | Línea | Qué poner |
   |---|---|
   | `server_name` (2 veces) | El nombre con que se va a entrar, por ejemplo `iso-trace.empresa.local` |
   | `ssl_certificate`, `ssl_certificate_key` | Las rutas del certificado de 10.4 (si usaste las sugeridas, quedan igual) |
   | `allow 10.0.0.0/8;` | La red que puede entrar. Ejemplos: `192.168.1.0/24` (una red de oficina), una línea `allow` por cada IP externa. Todo lo demás queda rechazado por `deny all` |

2. Permitirle a nginx conectarse a la API. SELinux, por defecto, no deja que nginx abra conexiones; sin este permiso, la web carga pero todos los pedidos a `/api/` dan **502**:

   ```bash
   sudo setsebool -P httpd_can_network_connect 1      # -P: queda guardado tras reiniciar
   ```

3. Probar la configuración y arrancar nginx (en CentOS no arranca solo al instalarlo):

   ```bash
   sudo nginx -t                  # debe decir "syntax is ok" y "test is successful"
   sudo systemctl enable --now nginx
   ```

   Después de cada cambio en la configuración: `sudo nginx -t && sudo systemctl reload nginx`.

   El `nginx.conf` de CentOS trae su propio sitio de ejemplo en el puerto 80. No hace falta tocarlo: solo responde a quien entre por IP o con otro nombre.

4. Que el nombre apunte al servidor: pedir un registro DNS (`iso-trace.empresa.local` → IP del servidor). Para probar sin DNS, en tu PC agregar la línea `IP-del-servidor  iso-trace.empresa.local` al archivo `C:\Windows\System32\drivers\etc\hosts`.

#### 10.6 Usuario y contraseña (recomendado si se accede desde afuera de la red)

La API no tiene usuarios propios. Si la web se va a usar desde fuera de la red interna, además de limitar por IP conviene pedir usuario y contraseña:

```bash
sudo dnf install -y httpd-tools          # trae htpasswd (no instala Apache)
sudo htpasswd -c /etc/nginx/iso-trace.htpasswd nombre_usuario     # -c solo la primera vez
sudo htpasswd /etc/nginx/iso-trace.htpasswd otro_usuario          # para agregar más
```

En `/etc/nginx/conf.d/iso-trace.conf`, quitar el `#` de las dos líneas `auth_basic`, y después `sudo nginx -t && sudo systemctl reload nginx`. Para que entren desde cualquier IP solo con usuario y contraseña, cambiar `deny all;` por `allow all;`.

#### 10.7 Abrir el firewall

```bash
sudo firewall-cmd --permanent --add-service=https
sudo firewall-cmd --permanent --add-service=http     # solo redirige a HTTPS (y lo usa Let's Encrypt)
sudo firewall-cmd --reload
sudo firewall-cmd --list-services                    # debe incluir ssh, http y https
```

Los puertos 8000 (API) y 8765 (MCP) **no** se abren: solo escuchan dentro del servidor. Si hay un firewall de la red o del proveedor de nube, también hay que permitir el 443 hacia este servidor.

#### 10.8 Comprobar

- En el servidor: `systemctl status iso-trace-api nginx --no-pager` (los dos `active (running)`) y `getsebool httpd_can_network_connect` (`--> on`).
- Desde una PC permitida: abrir `https://iso-trace.empresa.local`, buscar un documento y abrir su detalle.
- Desde una IP no permitida: debe responder **403 Forbidden**.

---

## Paso 11 (solo producción). Ingesta programada y respaldos

**Para qué:** que en producción la base se mantenga al día sola y quede respaldada todos los días. **En un servidor de desarrollo este paso no se hace**: la ingesta se corre a mano (`iso-trace ingest --incremental -v`) y no hay respaldo automático.

Un servidor de desarrollo pasa a producción haciendo solo este paso; no hay que repetir nada de los anteriores. Desde ese momento `update.sh` pausa la ingesta programada durante cada actualización y la reactiva al terminar.

### 11.1 Ingesta y reintento programados

1. Copiar las plantillas y avisarle a systemd:

   ```bash
   sudo cp /opt/iso-trace/app/deploy/systemd/iso-trace-ingest.* \
           /opt/iso-trace/app/deploy/systemd/iso-trace-retry.* /etc/systemd/system/
   sudo systemctl daemon-reload
   ```

2. **Solo si los documentos están montados** (opción B del paso 6): editar las copias recién hechas (no las del clon, para que `update.sh` pueda seguir actualizándolo) y quitar el `#` de la línea `#RequiresMountsFor=/srv/iso-trace/documents`. Así la ingesta no corre si el montaje no está disponible:

   ```bash
   sudo nano /etc/systemd/system/iso-trace-ingest.service
   sudo nano /etc/systemd/system/iso-trace-retry.service
   sudo systemctl daemon-reload
   ```

3. Activar los dos timers (`--now` además los deja programados ya):

   ```bash
   sudo systemctl enable --now iso-trace-ingest.timer iso-trace-retry.timer
   ```

   Los `.service` **no** se activan: los disparan sus timers.

**Comprobar:**

```bash
systemctl list-timers 'iso-trace*'            # ingest y retry, con su próxima ejecución
sudo systemctl start iso-trace-ingest         # una ingesta ya, como la haría el timer
iso-trace runs list                           # aparece la corrida
```

### 11.2 Respaldo diario

1. Copiar las plantillas, avisarle a systemd y activar el timer:

   ```bash
   sudo cp /opt/iso-trace/app/deploy/systemd/iso-trace-backup.* /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now iso-trace-backup.timer
   ```

**Comprobar:**

```bash
sudo systemctl start iso-trace-backup         # un respaldo ya
sudo ls -l /var/backups/iso-trace             # iso-AAAA-MM-DD.db y catalog-AAAA-MM-DD.tar.gz
systemctl list-timers 'iso-trace*'            # ahora también backup
```

Los respaldos quedan en `/var/backups/iso-trace`: `iso-AAAA-MM-DD.db` (la base) y `catalog-AAAA-MM-DD.tar.gz` (el catálogo), durante 14 días. Conviene copiarlos fuera del servidor.

**Restaurar una base:**

```bash
sudo systemctl stop iso-trace-mcp iso-trace-ingest.timer iso-trace-retry.timer
sudo cp /var/backups/iso-trace/iso-AAAA-MM-DD.db /var/lib/iso-trace/iso.db
sudo rm -f /var/lib/iso-trace/iso.db-wal /var/lib/iso-trace/iso.db-shm
sudo chown isotrace:isotrace /var/lib/iso-trace/iso.db
sudo systemctl start iso-trace-mcp iso-trace-ingest.timer iso-trace-retry.timer
```

---

## Operación diaria

| Quiero… | Comando |
|---|---|
| Ver si el MCP está corriendo | `systemctl status iso-trace-mcp` |
| Ingerir a mano (documentos nuevos o modificados) | `iso-trace ingest --incremental -v` |
| Ver el resultado de las ingestas | `iso-trace runs list` · `iso-trace runs show <id>` |
| Ver las incidencias | `iso-trace validate` · `iso-trace issues list` |
| Ver los logs del MCP en vivo | `journalctl -u iso-trace-mcp -f` |
| Ver el log de una ingesta o la auditoría del MCP | `/var/lib/iso-trace/logs/` (`ingest-NNNNN-fecha.log`, `mcp-AAAAMMDD.log`) |
| Aplicar una edición del catálogo | Editar `/var/lib/iso-trace/catalog/<norma>.csv` y correr `iso-trace escanear-textuales` |
| Liberar una ingesta colgada | `iso-trace ingest --incremental --force-unlock` |
| Actualizar a la última versión de Git | `sudo /opt/iso-trace/app/deploy/update.sh` |
| *Producción (paso 11):* ver cuándo corren la próxima ingesta y el próximo respaldo | `systemctl list-timers 'iso-trace*'` |
| *Producción (paso 11):* ingerir ya, como lo haría el timer | `sudo systemctl start iso-trace-ingest` |
| *Producción (paso 11):* ver los respaldos | `sudo ls -l /var/backups/iso-trace` |
| *Con el paso 10A:* abrir la web desde tu PC | `ssh -N iso-trace` y entrar a http://localhost:4173 ([10A.3](#10a3-conectarte-desde-tu-pc-cada-vez)) |
| *Con el paso 10A:* ver si la web y la API están corriendo | `systemctl status iso-trace-web iso-trace-api` |
| *Con el paso 10B:* ver si la web y la API están corriendo | `systemctl status nginx iso-trace-api` |
| *Con el paso 10B:* ver quién entra a la web | `sudo tail -f /var/log/nginx/access.log` |
| *Con el paso 10B:* agregar un usuario de la web | `sudo htpasswd /etc/nginx/iso-trace.htpasswd nombre_usuario` |

### Actualizar a una versión nueva

Después de subir cambios a GitHub, en el servidor:

```bash
sudo /opt/iso-trace/app/deploy/update.sh
```

Se puede ejecutar desde cualquier directorio (conviene `cd /tmp` antes); el único clon es `/opt/iso-trace/app` y Git se usa siempre como `isotrace` (ver [ubicaciones-servidor.md](ubicaciones-servidor.md#actualizar-el-código-desde-git)). El script trae el código, actualiza las dependencias, recompila la web si está instalada (paso 10), pausa la ingesta programada si está activada (solo producción, paso 11; espera a que termine la que esté en curso), aplica las migraciones de la base con `iso-trace db init`, reinicia el MCP y reactiva la ingesta programada que había pausado. En desarrollo muestra «Sin ingesta programada» y sigue. Se puede volver a correr si algo falla a mitad de camino.

En desarrollo, conviene no correr `iso-trace ingest` mientras se ejecuta `update.sh`.

Si el cambio modificó alguna plantilla de `deploy/systemd/`, copiarla otra vez a `/etc/systemd/system/` (paso 7, o 11 en producción, repitiendo la edición de `RequiresMountsFor` del 11.1 si la habías hecho), correr `sudo systemctl daemon-reload` y reiniciar lo que corresponda.

> El MCP **no** migra la base al arrancar: si la base está desactualizada, no arranca. Por eso, si actualizás a mano con `git pull`, hay que correr `iso-trace db init` antes de `sudo systemctl restart iso-trace-mcp`.

### Respaldos

- **Producción:** respaldo diario automático; dónde quedan y cómo restaurar, en el [paso 11.2](#112-respaldo-diario).
- **Desarrollo:** no hay respaldo automático. La base se puede rehacer con una ingesta, pero las ediciones a mano del catálogo (nombres, alias, `exclusiones.txt`) no. Antes de algo riesgoso, por ejemplo editar el catálogo, se puede hacer un respaldo a mano con el mismo script (deja los archivos en `/var/backups/iso-trace`):

  ```bash
  cd /tmp
  sudo -u isotrace /opt/iso-trace/app/deploy/backup.sh
  ```

  Para restaurarlo, los mismos comandos del 11.2, pero deteniendo y arrancando solo `iso-trace-mcp` (en desarrollo no hay timers).

### Cambiar el token del MCP

1. Generar uno nuevo (paso 5.2) y reemplazarlo en `/opt/iso-trace/app/.env`.
2. `sudo systemctl restart iso-trace-mcp`.
3. Reemplazarlo en el `.env` del chatbot y reiniciar el chatbot.

## Problemas frecuentes

| Síntoma | Causa probable y solución |
|---|---|
| `iso-trace-mcp` no arranca: «La base no está inicializada o está desactualizada» | Falta migrar: `iso-trace db init` y `sudo systemctl restart iso-trace-mcp` |
| `iso-trace-mcp` no arranca: «El transporte HTTP exige ISO_MCP_TOKEN» | `ISO_MCP_TOKEN` está vacío en `/opt/iso-trace/app/.env` (paso 5) |
| El chatbot recibe «connection refused» | El MCP no está corriendo: `journalctl -u iso-trace-mcp -n 50` |
| El chatbot recibe 401 con token | El token del chatbot no coincide con el de ISO Trace, o se cambió sin reiniciar `iso-trace-mcp` |
| El chatbot recibe 421 o «Invalid Host header» | Usa la IP o el nombre del servidor en la URL; tiene que ser `http://127.0.0.1:8765/mcp` |
| La ingesta no encuentra documentos | `ISO_DOCUMENTS_DIR`, la estructura por norma o los permisos de `/srv/iso-trace/documents`; ver la salida de `iso-trace ingest -v` o, en producción, `journalctl -u iso-trace-ingest -n 50` |
| `systemctl` dice `Unit iso-trace-ingest.timer not loaded` (o `…backup…`) | Es un servidor de desarrollo: la ingesta programada y el respaldo no están instalados. Es lo esperado; se instalan en el paso 11, solo en producción |
| La ingesta falla con la carpeta montada | El montaje se cayó: `sudo mount -a` y revisar las credenciales |
| «La ingesta N está en curso desde…» y no hay ninguna | Una corrida anterior quedó colgada: `iso-trace ingest --incremental --force-unlock` |
| `curl`, `uv`, `npm` o `git` se quedan esperando o dan `timed out` | El servidor no sale a internet directo: configurar el proxy (paso 0). Si funciona con tu usuario pero no con `sudo`, falta `/etc/sudoers.d/proxy` (paso 0.3) |
| `iso-trace mcp check --remote` o `curl http://127.0.0.1:8765/…` dan un error del proxy (403, 502 o una página HTML) | `no_proxy` no incluye `127.0.0.1,localhost` (paso 0.2) |
| `git pull` o `git clone` dan timeout con proxy (URL `git@github.com:…`) | Falta `/opt/iso-trace/.ssh/config` con `ncat` (paso 3), o el proxy no deja pasar `ssh.github.com:443`: usar la alternativa por HTTPS (paso 3) |
| `ssh -T git@github.com` da `kex_exchange_identification: Connection closed by remote host` y `UNKNOWN port 65535` | El proxy acepta el túnel pero corta lo que no es HTTPS. Usar la alternativa por HTTPS (paso 3) o pedir a infraestructura una excepción para `ssh.github.com:443` |
| `git clone https://…` se queda en «Cloning into…» hasta dar timeout | git no está usando el proxy (`sudo` descartó las variables): `sudo -H -u isotrace git config --global http.proxy http://proxy.empresa.local:3128` (paso 3, alternativa HTTPS) |
| `update.sh` falla con `Authentication failed` (clon por HTTPS) | El token venció o se revocó: renovarlo (paso 3, alternativa HTTPS) |
| `sudo: uv: command not found` | En CentOS, `sudo` no busca en `/usr/local/bin`: escribir `/usr/local/bin/uv` |
| `Permission denied` o `could not change directory` con `sudo -u isotrace …` | Estás parado en tu carpeta personal, a la que `isotrace` no puede entrar: `cd /tmp` y repetir |
| Un servicio no arranca con `status=203/EXEC` o `Permission denied` en `journalctl` | Etiquetas de SELinux incorrectas en el código o el Python (pasa si se copió o movió algo a `/opt/iso-trace` desde otra carpeta): `sudo restorecon -R /opt/iso-trace` y reiniciar el servicio. Para ver qué rechazó SELinux: `sudo ausearch -m avc -ts recent` |
| *Web por túnel:* el navegador no conecta a `localhost:4173` | 1) La conexión SSH con el túnel se cerró, o se abrió sin `LocalForward`/`-L` (10A.3). Con PuTTY, revisar que el túnel esté agregado antes de conectar. 2) La web no está corriendo en el servidor: `systemctl status iso-trace-web` y `journalctl -u iso-trace-web -n 50` |
| *Web por túnel:* `ssh` dice `bind [127.0.0.1]:4173: Address already in use` | Si tenés otra conexión con el túnel abierta, es inofensivo: la web anda por esa. Si no, algo de tu PC usa el 4173: en `.ssh\config` cambiar a `LocalForward 8080 127.0.0.1:4173` y abrir `http://localhost:8080` |
| *Web por túnel:* `ssh` dice `channel …: open failed: administratively prohibited` | El servidor SSH no permite túneles: pedir que `/etc/ssh/sshd_config` tenga `AllowTcpForwarding yes` (en CentOS viene así por defecto) |
| *Web por túnel:* `iso-trace-web` no arranca y el journal dice `Port 4173 is already in use` | Otro programa usa el 4173 en el servidor (por ejemplo un `vite preview` levantado a mano): ver cuál con `sudo ss -ltnp 'sport = :4173'`, cortarlo y `sudo systemctl restart iso-trace-web` |
| *Web por túnel:* `iso-trace-web` no arranca con `status=203/EXEC` o `Cannot find module …vite.js` | Falta Node.js o la web no se instaló: repetir 10A.1 y `sudo systemctl restart iso-trace-web` |
| *Web por túnel:* la web abre pero no trae datos y `journalctl -u iso-trace-web` muestra `http proxy error … ECONNREFUSED` | La API no está corriendo: `sudo systemctl restart iso-trace-api`. Si no arranca, `journalctl -u iso-trace-api -n 50` (si dice que la base está desactualizada, `iso-trace db init`) |
| *Web con nginx:* «502 Bad Gateway» | 1) La API no está corriendo: `journalctl -u iso-trace-api -n 50` (si dice que la base está desactualizada, `iso-trace db init`). 2) Si la API responde a `curl -s http://127.0.0.1:8000/api/health`, SELinux no deja que nginx se conecte: `sudo setsebool -P httpd_can_network_connect 1` (10.5). En `/var/log/nginx/error.log` aparece `Permission denied` al conectar a `127.0.0.1:8000` |
| *Web con nginx:* «403 Forbidden» | 1) Tu IP no está en las líneas `allow` de la configuración de nginx (10.5). 2) Si pasa desde una IP permitida, la web tiene una etiqueta de SELinux incorrecta: `sudo restorecon -R /var/www/iso-trace` |
| *Web con nginx:* nginx no arranca y `error.log` dice `Permission denied` al leer el certificado | Etiqueta de SELinux del certificado (se movió con `mv`): `sudo restorecon -v /etc/pki/tls/certs/iso-trace.crt /etc/pki/tls/private/iso-trace.key` |
| *Web con nginx:* la página carga pero al recargar una ruta da 404 | Falta `try_files $uri /index.html;` en la configuración de nginx |
| *Web con nginx:* el navegador no conecta | El puerto 443 está cerrado en firewalld (10.7), nginx no está activo (`sudo systemctl enable --now nginx`), o el nombre no apunta al servidor (10.5.4) |
| *Web con nginx:* después de reiniciar el servidor la web no responde | nginx se arrancó sin `enable`: `sudo systemctl enable --now nginx` |
| *Web con nginx:* `nginx -t` falla | Error de escritura en la configuración: el mensaje indica el archivo y la línea |
| `update.sh` falla en `git pull` | Hay cambios locales en el clon. No hay que editar archivos en `/opt/iso-trace/app` (salvo `.env`, que Git ignora). Ver cuáles con `sudo -u isotrace git -C /opt/iso-trace/app status` y descartarlos con `sudo -u isotrace git -C /opt/iso-trace/app checkout -- <archivo>` |

## Seguridad

- **Token:** `.env` con permisos 600 y dueño `isotrace`; el `.env` del chatbot, con los mismos permisos y dueño su usuario. Ninguno se sube a Git.
- **Red:** el MCP solo escucha en `127.0.0.1` y exige token; nunca se publica. Sin el paso 10B no se abre ningún puerto en firewalld (el túnel SSH del 10A usa el puerto 22, que ya está abierto).
- **SELinux:** queda activo (`enforcing`). Con el paso 10B, el único permiso que se agrega es `httpd_can_network_connect`, para que nginx llegue a la API.
- **Web por túnel SSH (paso 10A):** la web y la API escuchan solo en `127.0.0.1`; desde afuera llega únicamente quien tiene usuario SSH en el servidor. Ojo: como quedan siempre levantadas, cualquier usuario con sesión en el servidor también puede llegar a ellas, porque la API no tiene autenticación propia.
- **Web con nginx (paso 10B):** la API no tiene autenticación propia, así que nginx limita quién entra (por IP y, si se accede desde afuera de la red, con usuario y contraseña). Siempre por HTTPS. La API sigue escuchando solo en `127.0.0.1`.
- **GitHub:** la deploy key (o el token, con la alternativa HTTPS) solo puede leer este repositorio. El token queda en texto plano en `/opt/iso-trace/.git-credentials`, con permisos 600 y solo legible por `isotrace`; ponerle vencimiento y revocarlo en GitHub si el servidor se da de baja.
- **Credenciales de la carpeta compartida:** en un archivo aparte con permisos 600.
- **Logs:** las ingestas y la auditoría del MCP registran nombres de documentos internos; no se comparten fuera del equipo.
- **Datos que salen hacia el LLM:** con `ISO_MCP_INCLUDE_EXCERPTS=false` el MCP no envía extractos de los documentos al chatbot y, por lo tanto, tampoco al proveedor del LLM.

## Otras distribuciones (Ubuntu o Debian)

La guía está escrita para CentOS Stream 9 (y sirve igual para RHEL, Rocky y Alma 9). En Ubuntu 24.04 o Debian 12 todo lo demás es igual, salvo esto:

| Paso | CentOS Stream 9 (esta guía) | Ubuntu / Debian |
|---|---|---|
| 1 | `sudo dnf install -y git curl sqlite rsync tar nano` | `sudo apt install -y git curl sqlite3 rsync ca-certificates` |
| 8, 10.7 | firewalld: `sudo firewall-cmd --permanent --add-service=https` | ufw: `sudo ufw allow OpenSSH`, `sudo ufw allow 443/tcp`, `sudo ufw enable` |
| 10.1 | `sudo dnf module enable -y nodejs:22` y `sudo dnf install -y nodejs npm nginx` | `curl -fsSL https://deb.nodesource.com/setup_22.x \| sudo -E bash -` y `sudo apt install -y nodejs nginx` |
| 10.4 | Certificado en `/etc/pki/tls/certs` y `/etc/pki/tls/private`; certbot desde EPEL | En `/etc/ssl/certs` y `/etc/ssl/private` (cambiarlo en la plantilla de nginx); `sudo apt install -y certbot python3-certbot-nginx` |
| 10.5 | `/etc/nginx/conf.d/iso-trace.conf` y `systemctl enable --now nginx` | `/etc/nginx/sites-available/iso-trace.conf`, enlace en `sites-enabled/`, borrar `sites-enabled/default` y `systemctl reload nginx` |
| 10.6 | `sudo dnf install -y httpd-tools` | `sudo apt install -y apache2-utils` |
| SELinux | `restorecon` y `setsebool` donde lo indica la guía | No hay SELinux: omitir esos comandos |
