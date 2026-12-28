# Operación de combusCL

Procedimientos para poner en marcha y mantener el pipeline. El diseño y sus razones están en [`design/technical-design.md`](design/technical-design.md).

Convenciones: nunca pegues contraseñas ni cadenas de conexión en issues, PRs ni chats. Los secretos se configuran con `gh secret set NOMBRE` (pide el valor por entrada estándar, así no queda en el historial del shell) o en la web de GitHub.

## 1. Puesta en marcha

### 1.1 Supabase

1. Crea un proyecto (plan gratuito). Elige una región cercana (por ejemplo, South America – São Paulo) y guarda la contraseña de la base.
2. En **Project Settings → Database → Connection string**, copia la cadena del **Session pooler** (puerto 5432). La conexión directa usa IPv6 y los runners de GitHub no la alcanzan. Tiene la forma:

   ```
   postgresql://postgres.<ref>:<contraseña>@<host-del-pooler>:5432/postgres
   ```

3. Prepara el rol de la aplicación, una sola vez y con la cadena de administrador (usuario `postgres.<ref>`). No necesitas `psql` instalado:

   ```bash
   docker run --rm -v "$PWD/db:/db:ro" postgres:17 \
     psql "<cadena-de-administrador>" -v ON_ERROR_STOP=1 \
     -v app_password='<contraseña-nueva-para-combus_ingest>' -f /db/bootstrap.sql
   ```

   El script es repetible: volver a ejecutarlo no rompe nada y sirve para rotar la contraseña.

4. Arma la cadena de la aplicación. En el pooler el usuario lleva el identificador del proyecto: `combus_ingest.<ref>`.

   ```
   postgresql://combus_ingest.<ref>:<contraseña-nueva>@<host-del-pooler>:5432/postgres
   ```

   Esta es la que va en `DATABASE_URL`. La de administrador no se guarda en ningún lado después del paso 3.

### 1.2 Primera ejecución local

Con un `.env` local (ignorado por git) con `DATABASE_URL` y las variables `CNE_*` (ver `.env.example`):

```bash
uv run combus migrate    # crea las tablas con el rol combus_ingest
uv run combus ingest     # primera ingesta
uv run combus health     # debe decir OK
```

Ejecútalos tú mismo en tu terminal: así las credenciales no pasan por ninguna conversación.

### 1.3 GitHub

Secretos (cifrados, nunca visibles después de guardarlos):

| Nombre | Contenido |
|---|---|
| `CNE_EMAIL`, `CNE_PASSWORD` | Credenciales de la cuenta del CNE |
| `DATABASE_URL` | Cadena de `combus_ingest` del paso 1.1.4 |

Variables (no secretas, visibles):

| Nombre | Contenido |
|---|---|
| `CNE_BASE_URL`, `CNE_LOGIN_PATH`, `CNE_STATIONS_PATH` | URL base y rutas de la API (no están fijadas en el código) |
| `INGEST_ENABLED` | `true` para activar la ingesta automática y el chequeo de salud programado |

```bash
gh secret set CNE_EMAIL
gh secret set CNE_PASSWORD
gh secret set DATABASE_URL
gh variable set CNE_BASE_URL --body 'https://…'
gh variable set CNE_LOGIN_PATH --body '/…'
gh variable set CNE_STATIONS_PATH --body '/…'
```

Antes de activar lo automático, prueba una vez a mano: **Actions → Ingest → Run workflow**. Si termina en verde, actívalo:

```bash
gh variable set INGEST_ENABLED --body true
```

### 1.4 Respaldos

El repositorio es público: los respaldos **no** pueden ir a artifacts de Actions (cualquiera los descargaría). Necesitan un bucket S3-compatible privado. Con Cloudflare R2 (plan gratuito):

1. Crea un bucket privado (por ejemplo `combus-backups`).
2. Crea un token de API con permiso de lectura y escritura **solo sobre ese bucket**.
3. Agrega una regla de ciclo de vida que borre objetos de más de 90 días (esa es la retención).
4. Configura:

   | Tipo | Nombre | Contenido |
   |---|---|---|
   | Secreto | `BACKUP_S3_ENDPOINT` | `https://<account-id>.r2.cloudflarestorage.com` |
   | Secreto | `BACKUP_S3_BUCKET` | Nombre del bucket |
   | Secreto | `BACKUP_S3_ACCESS_KEY_ID` | Del token |
   | Secreto | `BACKUP_S3_SECRET_ACCESS_KEY` | Del token |
   | Variable | `BACKUP_ENABLED` | `true` |
   | Variable (opcional) | `PG_CLIENT_VERSION` | Versión mayor de Postgres de Supabase si es mayor que 17 |

5. Lánzalo una vez a mano (**Actions → Backup → Run workflow**). El workflow descarga el dump, **lo restaura en una base de prueba** y verifica que tenga estaciones antes de subirlo.

### 1.5 Programador externo (Cloudflare Workers)

El Worker de `scheduler/` dispara `ingest.yml` cada hora. Requiere que `ingest.yml` con el input `automated` ya esté en `main`.

1. En GitHub, crea un token *fine-grained* (**Settings → Developer settings**): solo el repositorio `combus-cl`, permiso **Actions: Read and write** y un vencimiento que puedas recordar.
2. Con una cuenta de Cloudflare (plan gratuito), desde `scheduler/`:

   ```bash
   npx wrangler@4 login
   npx wrangler@4 deploy
   npx wrangler@4 secret put GITHUB_TOKEN   # pega el token cuando lo pida
   ```

3. Tras el siguiente minuto 7, comprueba que aparezca la corrida en **Actions → Ingest**. Si no, revisa los errores en el panel de Cloudflare (**Workers → combus-scheduler → Logs**).

Para renovar el token, crea uno nuevo y repite `secret put`. Para cambiar la frecuencia, edita `crons` en `scheduler/wrangler.toml` y vuelve a desplegar.

## 2. Operación

| Necesidad | Cómo |
|---|---|
| Detener todo el tráfico al CNE | `gh variable set INGEST_ENABLED --body false` |
| Forzar una ingesta que las guardas abortan (cierre masivo legítimo) | Actions → Ingest → Run workflow → `force`, o `uv run combus ingest --force` |
| Reprocesar un payload idéntico (p. ej. tras cambiar la normalización) | `--reprocess` |
| Ver el estado | `uv run combus health` |
| Ver por qué falló una corrida | `SELECT id, status, error_message FROM combus.ingestion_run ORDER BY id DESC LIMIT 10;` y, para el detalle por estación, `combus.ingestion_error` |
| Cambiar la ruta de la API | Actualizar las variables `CNE_*_PATH`; no requiere cambios de código |
| Rotar la contraseña de la base | Repetir el paso 1.1.3 con una contraseña nueva y actualizar el secreto `DATABASE_URL` |

### Medir la frecuencia de actualización del CNE

Tras una semana de corridas horarias:

```sql
SELECT extract(hour FROM started_at) AS hora, sum(prices_changed) AS cambios, count(*) AS corridas
FROM combus.ingestion_run
WHERE status = 'succeeded'
GROUP BY 1 ORDER BY 1;
```

Con el resultado se decide si la frecuencia horaria se mantiene o se reduce (cambiando `crons` en `scheduler/wrangler.toml`).

## 3. Restaurar un respaldo

Receta verificada en cada ejecución de `backup.yml`. Se restaura **como `combus_ingest`**, para que las tablas le pertenezcan, y omitiendo la entrada del schema (que `bootstrap.sql` ya creó):

```bash
# 1. Descarga el dump del bucket (aws s3 cp … combus.dump) y deja un proyecto Supabase vacío.
# 2. Prepara roles y schema (paso 1.1.3).
# 3. Restaura:
pg_restore -l combus.dump | grep -v " SCHEMA - combus " > toc.list
pg_restore --no-owner --exit-on-error -L toc.list \
  -d "<cadena-de-combus_ingest>" combus.dump
# 4. Comprueba:
uv run combus migrate    # debe decir «La base ya está al día»
uv run combus health
```

Usa un `pg_restore` de versión igual o superior a la del servidor. Después de restaurar, el historial y la bitácora de corridas quedan intactos, de modo que la siguiente ingesta continúa con normalidad.

## 4. Incidentes frecuentes

| Síntoma | Causa probable |
|---|---|
| `Ingesta fallida: OperationalError (sqlstate …)` | `DATABASE_URL` incorrecta o proyecto pausado. El detalle se omite de los logs públicos; reprodúcelo en local para verlo |
| `CneAuthError` | Credenciales del CNE rechazadas. No se reintenta; revisa los secretos |
| `GuardError: … caída de más del 20 %` o `… filas son inválidas` | Respuesta parcial o cambio de contrato del CNE. No se modificó ningún dato; revisa `ingestion_error` de esa corrida |
| `combus health` falla | Hace más de 3 h sin corrida exitosa: revisa si `INGEST_ENABLED` está en `true`, los logs del Worker y que su token no haya vencido |
| Supabase pausó el proyecto | Reactívalo desde su panel; la ingesta horaria evita la pausa por inactividad |
