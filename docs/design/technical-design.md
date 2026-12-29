# Diseño técnico: combusCL

Repositorio: `combus-cl` · Estado: **borrador v0.2** · Fecha: 2026-12-15

## 1. Objetivo y alcance

Construir un **pipeline de datos** que ingesta periódicamente las estaciones de servicio y sus precios de combustible desde la API del CNE, los normaliza en PostgreSQL (Supabase) y conserva el **historial de precios**.

**Dentro del alcance (v1):** autenticación contra la API del CNE, descarga, validación, normalización, carga idempotente, historial de precios, ejecución programada, observabilidad básica.

**Fuera del alcance (v1):** interfaz web/móvil, API pública, autenticación de usuarios. El diseño deja la base lista para sumarlos después (ver §11).

**Fuente única de la estructura de datos:** `db/schema.sql` (DDL, solo estructura) y `db/seed.sql` (catálogo inicial de combustibles). Este documento explica el modelo pero **no copia el DDL**; ante cualquier diferencia, manda `db/schema.sql`.

## 2. Hechos del origen

Medidos sobre una muestra completa descargada de la API:

| Dato | Valor |
|---|---|
| Estaciones | 1.817 (sin códigos duplicados; 77 con espacios sobrantes en `codigo`) |
| Filas de precio | 8.833 (25 estaciones sin `precios`) |
| Puntos de carga eléctrica | 221 |
| Marcas / comunas | 124 / 314 |
| Tamaño del payload | ~3,2 MB (JSON) |
| Combustibles | `93 95 97 DI KE GLP GNC` + variantes `A93 A95 A97 ADI AKE` |
| Prefijo `A` ⇔ `tipo_atencion = Autoservicio` | Se cumple en el 100 % de las filas |
| Unidades | `$/L` (8.778) y `$/m3` (55) |
| `fecha_actualizacion` | Va de 2021-02-04 a 2026-12-14: **hay precios obsoletos** |
| `en_mantenimiento = 1` | 2 estaciones |
| `horario_atencion` | `null` en 1.692; texto libre en 125 |
| Token de login | JWT con vida de 3.600 s (`exp − iat`) |
| Formato de coordenadas | 24 estaciones con espacios, `\r\n` o coma como separador decimal |

El volumen es pequeño (un ciclo completo cabe en memoria y se procesa en segundos), así que se prioriza la **simplicidad y la corrección** sobre el rendimiento.

**La ruta y el versionado de la API aún no son definitivos.** Por eso el código no los fija: la URL base, la ruta de login y la ruta de estaciones son configuración (`CNE_BASE_URL`, `CNE_LOGIN_PATH`, `CNE_STATIONS_PATH`), y la validación del contrato (§6) detecta cambios en el payload.

### Precios que alternan (observado en producción, 2026-12-29)

Con 13 días de historial, **76 estaciones** (4,2 %) y **452 series** alternan entre un precio base y otro más bajo: la serie baja y vuelve exactamente al mismo valor, al menos dos veces.

| Marca | Estaciones | Series | Diferencia |
|---|---|---|---|
| Shell | 53 | 318 | $15 |
| Shell | 21 | 126 | $6, $8, $10 o $12 |
| Combustibles JRB | 2 | 8 | $30 |

- **Es un piso**: la medición no cuenta las veces en que el precio bajo aparece dos o más veces seguidas.
- **Volumen**: en la mayoría de las corridas cambian entre 444 y 465 precios, en línea con estas series. El historial crece muy por encima de las ~106 mil filas anuales estimadas en §13: unas 2.600 diarias entre el 16 y el 29 de diciembre, a unos 125 bytes por fila.
- **Causa: desconocida.** En la serie revisada (`sh810104`, 93 asistido) la diferencia es siempre de $15, sin horario fijo. Hipótesis sin comprobar: el origen publica dos listas (p. ej. una con descuento) sobre el mismo registro.
- **Decisión**: la ingesta no cambia y se guarda lo que entrega el CNE. Para una interfaz de consulta, el «precio actual» de estas series no es fiable por sí solo: conviene mostrar ambos valores.
- **Pendiente**: comprobar en una estación qué es el precio bajo, consultar al CNE y revisar el tamaño de la base a fines de enero de 2027.

## 3. Decisiones clave

| # | Decisión | Motivo | Alternativa descartada |
|---|---|---|---|
| D1 | **Python 3.13** + `uv` | Versión estable y madura, con soporte de seguridad hasta oct. 2029 (3.12: oct. 2028); las dependencias elegidas la soportan. `uv` fija la versión en `.python-version` | 3.12, pip/poetry |
| D2 | CLI con Typer, **sin servidor** en v1 | Es un pipeline batch; FastAPI no aporta nada hasta que haya API | FastAPI desde ya |
| D3 | `httpx` + `tenacity` para HTTP | Timeouts y reintentos explícitos | `requests` |
| D4 | `pydantic` v2 para validar el payload | Falla con mensaje claro si el CNE cambia el contrato | dicts sueltos |
| D5 | **`psycopg` 3 contra la conexión Postgres de Supabase**, SQL explícito, sin ORM | Ver §5.5 | API REST de Supabase (supabase-py), SQLAlchemy ORM |
| D6 | Estructura en un único DDL (`db/schema.sql`); cambios posteriores como migraciones SQL numeradas en `db/migrations/` | Una sola fuente de verdad, sin herramienta de migraciones adicional | Alembic, DBML |
| D7 | **Snapshot completo en cada corrida** (full refresh) | La API no ofrece filtro por fecha; 3 MB no justifica complejidad incremental | Sync incremental |
| D8 | Ejecución en **GitHub Actions**, disparada cada hora por un **Cron Trigger de Cloudflare Workers** | Sin servidores; el `schedule` de GitHub omitía la mayoría de las corridas horarias | `schedule` de GitHub, cron en VM, Airflow |
| D9 | **Supabase** (PostgreSQL gestionado) en producción; Docker Compose con PostGIS en local | Decisión del proyecto; PostGIS disponible | Neon, servidor propio |
| D10 | Nunca borrar estaciones: se **desactivan** | Preserva el historial de precios y las FK | `ON DELETE CASCADE` hacia el historial |
| D11 | Se usa **DDL** y no DBML | Es ejecutable tal cual; DBML exigiría un paso de traducción | DBML |

## 4. Arquitectura

```
┌────────────────────┐   cron (cada hora)
│ GitHub Actions     │─────────────┐
└────────────────────┘             ▼
                          ┌─────────────────┐
                          │  combus ingest  │  (CLI Python)
                          └────────┬────────┘
   ┌───────────────┬───────────────┼────────────────┬──────────────┐
   ▼               ▼               ▼                ▼              ▼
 client.py      models.py      normalize.py      load.py       runs.py
 login+GET     pydantic        trim, mapeo       staging →     ingestion_run
 token en      validación      combustible/      upsert +      métricas y
 memoria       del contrato    modalidad         historial     guardas
 reintentos
   │                                                │
   ▼                                                ▼
API del CNE                              Supabase (Postgres, vía pooler)
```

### Flujo de una corrida

1. **Registrar la corrida**: insertar fila `ingestion_run` en estado `running`.
2. **Login** contra la API del CNE (credenciales por entorno). El token se mantiene solo en memoria y se renueva si la corrida supera su vida útil.
3. **Descargar** la lista de estaciones y calcular el `sha256` del cuerpo.
4. **Corto circuito**: si el hash es igual al de la última corrida exitosa, marcar `skipped_unchanged` y terminar.
5. **Validar** con pydantic. Las filas inválidas se registran en `ingestion_error` y se omiten; si superan el 2 % del total, la corrida **falla** sin escribir.
6. **Guardas de sanidad** (§8) antes de tocar los datos.
7. **Normalizar** a estructuras internas (§6).
8. **Cargar en una sola transacción** (§7).
9. **Cerrar la corrida** con contadores (`stations_seen`, `prices_changed`, `stations_deactivated`, duración).

## 5. Modelo de datos

Estructura completa en `db/schema.sql`. Todo vive en el schema `combus`.

### 5.1 Diagrama

```
region 1─┐
         └─< commune 1─┐
                       └─< station >─1 brand
                             │
                             ├─< station_service >─ service
                             ├─< station_charger
                             └─< station_price >─ fuel_type
                                  └─ station_price_history   (append-only)

ingestion_run 1─< ingestion_error
```

### 5.2 Tablas

| Tabla | Propósito | Notas |
|---|---|---|
| `region`, `commune` | Catálogo geográfico (código oficial como PK) | Se pueblan desde el payload |
| `brand` | Marca/distribuidor y su logo | Único por nombre; el logo se repite por marca en el origen |
| `service` | Catálogo de servicios de la estación (hoy 13) | Tolera servicios nuevos sin migración |
| `fuel_type` | Catálogo de combustibles: `93 95 97 DI KE GLP GNC` y su unidad | Se siembra con `db/seed.sql` |
| `station` | Estación; PK = `codigo` ya limpio | Ver §5.3 |
| `station_service` | Tabla puente estación ↔ servicio | Solo se guardan los servicios en `true` |
| `station_charger` | Puntos de carga eléctrica (0..n por estación, sin id en el origen) | `conexion` y `tipo_conexion` se guardan como vienen |
| `station_price` | Precio **vigente** por estación + combustible + modalidad | PK `(station_code, fuel_code, service_mode)` |
| `station_price_history` | Un precio por serie y fecha de la fuente; no se borra ni se acorta | Ver §5.4 |
| `ingestion_run` / `ingestion_error` | Bitácora operativa de cada corrida y sus incidencias | `severity` distingue `error` (se omitió la estación o el dato) de `warning` (se conservó con una corrección). Base de las guardas y de `combus health` |
| `schema_migration` | Migraciones numeradas ya aplicadas | Lo usa `combus migrate` (§13) |
| `v_station_price` (vista) | `station_price` + `is_stale` | `is_stale` = `source_updated_at` con más de **30 días** (ver §16). Es un flag de lectura: nunca borra ni omite datos. Significa «no actualizado», no «incorrecto». Cambiar el umbral implica reemplazar la vista |

### 5.3 Decisiones de modelado

| Observación del origen | Decisión |
|---|---|
| `precios` es un objeto con clave variable (código de combustible), no un arreglo | Tabla hija `station_price`: una fila por estación + combustible + modalidad |
| Estación sin `precios` (25 casos) | Se guarda igual, sin filas hijas |
| Mismo combustible en dos modalidades: prefijo `A` = autoservicio (`A93` vs `93`) | Se normaliza a `fuel_code` (`93`) + `service_mode` (`assisted` / `self_service`); la clave original queda en `raw_fuel_code` |
| Precio como string con 3 decimales | `NUMERIC(10,3)` con `CHECK (price > 0)` |
| Fecha y hora separadas, por precio | Una sola columna `source_updated_at TIMESTAMPTZ` (hora de Chile → UTC) |
| Lat/long como string | `NUMERIC(10,7)` y una columna `geog` (PostGIS, generada) con índice GIST para búsquedas por cercanía |
| Marca con logo repetido, a veces vacío o genérico | Tabla `brand` |
| Región y comuna repetidas en cada estación | Tablas `region` y `commune` |
| 13 booleanos fijos de servicios | Catálogo `service` + tabla puente (solo los `true`), en lugar de 13 columnas que exigirían una migración por cada servicio nuevo |
| `en_mantenimiento` y `horario_atencion` | Se conservan: `station.in_maintenance` y `station.opening_hours` (texto libre, sin parsear) |
| La estación puede desaparecer del origen | `station.is_active` y `station.last_seen_at`; nunca se borra (D10) |
| `razon_social`, `metodos_de_pago` | No se almacenan (ver §10) |

**Alternativas descartadas**

- *JSONB para `precios` y `servicios`*: la ingesta sería trivial, pero dificulta ordenar y filtrar por precio y calcular rankings por combustible.
- *Columnas booleanas por servicio en `station`*: más simple de consultar, pero cada servicio nuevo del CNE exigiría una migración.
- *Conservar la clave con prefijo `A` sin normalizar*: obligaría a cada consulta a conocer esa convención.
- *Lat/long con índice btree*: innecesario porque PostGIS está disponible en Supabase.

### 5.4 Historial de precios

- Una fila por `(estación, combustible, modalidad, source_updated_at)`. Se registra **antes** de actualizar `station_price`, comparando contra el precio vigente, en tres casos: la serie es nueva, cambió el precio o la fecha de la fuente, o la serie aún no tiene historial (se siembra; así el historial se autorrepara).
- Si el origen **corrige el precio sin cambiar la fecha**, la fila de esa fecha se actualiza al valor corregido. Es la única excepción a que el historial solo crezca: la alternativa (conservar el valor viejo) dejaría al historial contradiciendo al precio vigente.
- Si una serie desaparece y vuelve con el mismo precio y fecha, no se duplica nada.
- La FK a `station` es `ON DELETE RESTRICT`: el historial no se pierde por borrar una estación. Las estaciones no se borran, se desactivan (D10).
- **Carga inicial**: la primera corrida siembra el historial con el estado vigente.
- **Volumen estimado**: 8.833 series; con un cambio mensual por serie, ~106 mil filas al año. No hace falta particionar.
- El historial **no es regenerable**: la API solo entrega el estado vigente (ver §13, respaldos).

### 5.5 Acceso a Supabase: `psycopg` y no la API REST

Supabase ofrece dos vías: la API REST (PostgREST, vía `supabase-py`) y la conexión Postgres directa. Para este pipeline se elige **`psycopg` sobre la conexión Postgres**:

| Criterio | `psycopg` (elegido) | API REST de Supabase |
|---|---|---|
| Transacción única por corrida (§7) | Sí | No: cada request es su propia transacción; solo se lograría con funciones RPC |
| Carga masiva (`COPY`, tablas temporales) | Sí | No; inserciones en lotes JSON |
| `INSERT … ON CONFLICT`, `DISTINCT ON`, CTE de historial | SQL completo | Limitado a lo que expone PostgREST |
| Límite de filas por respuesta y por payload | Sin ese límite | Hay tope de filas por request que obliga a paginar |
| Superficie de seguridad | Credencial de BD, solo en CI | Requiere exponer el schema a la Data API y gobernarlo con RLS |

La API REST tendría sentido para un cliente web o móvil que lea datos con una clave `anon`. Ese es un caso de uso futuro, no el del pipeline.

**Cómo conectarse (puntos propios de Supabase):**

- La conexión directa (`db.<ref>.supabase.co`) usa IPv6, y los runners de GitHub Actions no tienen IPv6. Se usa el **pooler en modo sesión** (puerto 5432), que es compatible con IPv4 y con `COPY` y tablas temporales. Verificar esto contra la documentación vigente de Supabase al configurar el entorno.
- Si en el futuro se usara el pooler en modo transacción (puerto 6543), hay que desactivar las prepared statements en psycopg (`prepare_threshold=None`).
- El schema `combus` **no se expone** en la Data API de Supabase, y además todas las tablas tienen RLS habilitado sin políticas. Así, aunque se expusiera por error, `anon` y `authenticated` no leerían nada.
- El rol de la aplicación (`combus_ingest`) es **propietario de las tablas** (las crea `combus migrate` con ese rol); el propietario no está sujeto a RLS, así que no hacen falta políticas. Es un rol sin privilegios (sin superusuario, `CREATEROLE`, `CREATEDB` ni `BYPASSRLS`). No se usa `service_role` ni el usuario `postgres`. Lo prepara `db/bootstrap.sql`, una sola vez y con un administrador (§13); un test de integración (`test_roles.py`) comprueba que `migrate`, `ingest` y `health` funcionan con un rol así.
- PostGIS se instala en el schema `extensions` (convención de Supabase); el `search_path` de la sesión incluye `combus, extensions`.

## 6. Contrato y reglas de normalización

La validación pydantic es estricta con la forma esperada del payload (tipos y campos requeridos) y tolerante con campos desconocidos adicionales, que se ignoran.

| Campo origen | Regla |
|---|---|
| `codigo` | `strip()`; clave primaria de `station`. Vacío o duplicado en el payload → se omite la estación |
| `distribuidor.marca` | `strip()`; upsert en `brand` por nombre; el logo se actualiza si cambia |
| `distribuidor.logo` | Si termina en `/` (URL sin archivo) → `NULL`. Un logo nulo **no borra** uno ya guardado; si una marca trae varios logos distintos en un payload, se usa el primero y se advierte |
| `servicios` | Solo los `true` generan fila en `station_service`; las claves nuevas se agregan a `service` |
| `ubicacion.nombre_region` / `codigo_region` | `region.name` / `region.code`; el código debe tener 2 caracteres y el nombre no estar vacío, o se omite la estación |
| `ubicacion.nombre_comuna` / `codigo_comuna` | `commune.name` / `commune.code`; el código debe tener 5 caracteres, o se omite la estación |
| `ubicacion.direccion` | `station.address`; validar que no traiga mojibake y forzar UTF-8 al leer |
| `ubicacion.latitud/longitud` | Limpieza de formato en el modelo: `strip()` y coma → punto (24 estaciones traen espacios, saltos de línea o coma decimal). Luego `Decimal` con 7 decimales. Fuera de Chile (lat −56…−17, lon −110…−66, que incluye Isla de Pascua) → **la estación se conserva con coordenadas `NULL`** y se registra una advertencia (no se pierden sus precios) |
| `en_mantenimiento` | `station.in_maintenance` (`0/1` → boolean) |
| `horario_atencion` | `station.opening_hours`, tal cual |
| `punto_electrico[].tiene_cable` | `"SI"` → `true`, `"NO"` → `false`, otro → `NULL` |
| `punto_electrico[].conexion` | `station_charger.current_type`, tal cual (el origen tiene inconsistencias; no se corrigen) |
| `punto_electrico[].tipo_conexion` | `station_charger.connector_type`, con `strip()` |
| `punto_electrico[].potencia_unitaria_kw` / `cantidad_conectores` | `station_charger.power_kw` / `connector_count` |
| `precios.<clave>` | `fuel_code` = clave sin la `A` inicial **solo si** `tipo_atencion = Autoservicio`; `raw_fuel_code` conserva la clave original. Una clave desconocida se registra en `ingestion_error` y se omite esa fila, sin romper la corrida |
| `precios.*.tipo_atencion` | `Asistido` → `assisted`, `Autoservicio` → `self_service`; ante discrepancia con el prefijo, **manda `tipo_atencion`** y se registra una advertencia |
| `precios.*.unidad_cobro` | Se valida contra `fuel_type.unit` (si difiere, se omite el precio); no se almacena por fila |
| `precios.*.precio` | `Decimal` a 3 decimales; se omite si es `≤ 0` o no cabe en `NUMERIC(10,3)`. Dos claves que resuelven al mismo combustible y modalidad: se conserva la más reciente y se advierte |
| `fecha_actualizacion` + `hora_actualizacion` | Se combinan en zona `America/Santiago` y se almacenan como `TIMESTAMPTZ` |
| `razon_social`, `metodos_de_pago` | **No se almacenan** |

## 7. Carga idempotente

Todo dentro de **una transacción** (datos, incidencias y cierre de la corrida): si algo falla, se revierte y la corrida queda `failed`.

1. `CREATE TEMP TABLE stg_*` (`ON COMMIT DROP`) y `COPY` de las filas normalizadas.
2. Upsert de `region`, `commune`, `brand`, `service`, escribiendo solo las filas que cambian.
3. Upsert de `station`. `last_seen_at` se actualiza siempre; `updated_at` solo si cambió algún dato (incluida la reactivación).
4. Servicios: se borran los que ya no están y se insertan los nuevos (`station_service`).
5. Puntos de carga: no tienen identificador en el origen, así que se compara el contenido por estación y **solo se reemplazan los de las estaciones cuyo conjunto cambió**; así los `id` no se regeneran en cada corrida.
6. Historial (§5.4): insertar en `station_price_history` las filas de `stg_price` cuyo `(precio, source_updated_at)` difiera del vigente, antes de modificar `station_price`.
7. Upsert de `station_price` solo de las filas distintas; se eliminan las series ausentes del payload para las estaciones presentes (incluidos los precios omitidos por inválidos).
8. Desactivar las estaciones no vistas en esta corrida (`is_active = false`), **excepto** las cuya fila vino inválida en esta corrida: no se sabe si siguen existiendo.

Cargar dos veces el mismo payload no escribe ningún dato (solo cambia `last_seen_at`). Esa es la propiedad principal y está cubierta por tests; `combus ingest --reprocess` permite ejecutarla aunque el hash no haya cambiado.

**Orquestación** (`ingest.py`): la conexión va en `autocommit` y cada transacción se abre explícitamente. La corrida se registra y se confirma antes de descargar, de modo que un fallo deja siempre una fila `failed` con su motivo. El corto circuito por hash compara con la última corrida `succeeded`.

## 8. Guardas de sanidad

Evitan que una respuesta parcial o corrupta del CNE desactive o reemplace datos buenos. Se evalúan **antes de escribir cualquier dato** (`guards.py`); si una falla, la corrida queda `failed` con el motivo y no se modifica nada.

| Guarda | Condición de aborto |
|---|---|
| Payload vacío | La lista no trae ninguna estación |
| Filas inválidas | Más del **2 %** de las filas del payload (inválidas por contrato o rechazadas al normalizar) |
| Caída de volumen | Las estaciones válidas son menos del **80 %** de las de la última corrida `succeeded` (más de 20 % de caída). Sin corrida previa no hay con qué comparar |

- Un payload que no es una lista JSON o no se puede parsear falla siempre, con o sin `--force`.
- Las corridas `failed` y `skipped_unchanged` no sirven de referencia: se compara con la última `succeeded`. Una corrida forzada sí pasa a ser la nueva referencia.
- Cuando una guarda aborta, igualmente se registran en `ingestion_error` las incidencias de esa corrida, para poder diagnosticar qué llegó mal.
- `combus ingest --force` omite las tres guardas (caso: cierre masivo legítimo de estaciones).
- Los límites son constantes de `guards.py`; los porcentajes se evalúan con enteros, sin redondeos.
- **No hay validación de rangos de precio.** Un precio atípico pero positivo se carga tal cual: cualquier umbral por combustible sería arbitrario y rechazaría datos legítimos (ver §16).

## 9. Errores, reintentos y observabilidad

- **Red**: timeout de 30 s de conexión y 120 s de lectura; hasta 4 reintentos con backoff exponencial y jitter para `5xx`, `429` y errores de conexión. `401` → relogin una sola vez.
- **Logging**: `structlog` en JSON, con `run_id` en cada línea.
- **Alertas**: el job de GitHub Actions falla con exit code ≠ 0 → GitHub notifica por correo. Además, `combus health` verifica que la última corrida exitosa (`succeeded` o `skipped_unchanged`, que también prueba que se descargó y comparó el payload) tenga menos de 3 h, medido con el reloj de la base. Se ejecuta como último paso de `ingest.yml` y como comprobación independiente (`health.yml`, cada 3 h), que detecta que el programador externo dejó de disparar (Worker caído o token vencido).
- **Límite de las alertas**: si GitHub desactiva los workflows programados que quedan (health y backup) (p. ej. por 60 días sin actividad), nada avisa. Un heartbeat externo (un servicio que espere un ping de cada corrida) cerraría ese hueco; no está en v1.
- **Métricas**: las columnas de `ingestion_run` bastan en v1 (consultables con SQL).

## 10. Seguridad y privacidad

- **Credenciales**: `CNE_EMAIL`, `CNE_PASSWORD` y `DATABASE_URL` solo por variables de entorno (secrets de GitHub en CI, `.env` ignorado por git en local). `.env.example` documenta los nombres sin valores.
- **Datos personales**: `razon_social` incluye nombres y RUT de personas naturales y no se necesita; por eso no se ingesta.
- **Base de datos**: rol de aplicación sin privilegios de superusuario; `sslmode=require`; schema fuera de la Data API y RLS habilitado (§5.5).
- **Dependencias**: lockfile (`uv.lock`) y Dependabot semanal.

### Uso responsable de la API del CNE

No hay documentación oficial de límites ni de términos de uso. Mientras no se aclaren, se adoptan estos resguardos:

- **Tráfico mínimo**: una corrida por hora, que son dos peticiones (login y descarga), sin paralelismo y con backoff ante errores (§9). Si la medición de §13 muestra que los datos cambian con menos frecuencia, se reduce.
- **Identificación**: `User-Agent` descriptivo (`combusCL/<versión>`), sin datos personales.
- **`429` y `5xx`**: se respeta `Retry-After` (segundos o fecha HTTP) con un tope de 60 s; sin esa cabecera se usa el backoff propio.
- **Sin redistribución**: los datos son de uso interno. No se publica una API ni un conjunto de datos derivado hasta aclarar los términos de uso con el CNE.
- **Credenciales propias**: cuenta propia del proyecto, solo en secrets, sin compartirlas. Un `401/403` en el login no se reintenta: se corta y se alerta, en lugar de insistir.
- **Interruptor**: las ejecuciones automáticas solo corren con la variable de repositorio `INGEST_ENABLED=true`; ponerla en `false` detiene el tráfico al CNE de inmediato, sin tocar código.

### Repositorio público

El repositorio es público, lo que condiciona la operación:

- **Los logs de Actions son visibles para cualquiera.** El CLI no imprime valores de entrada ni credenciales, y los errores de conexión a la base se reducen a su tipo y `sqlstate` (psycopg incluiría el host y el usuario del servidor).
- **Los artifacts de Actions también son descargables**, por eso los respaldos **no** se guardan allí: sería redistribuir los datos (contradice el resguardo anterior). Van a un bucket privado (§13).
- Los secrets no están disponibles para PRs de forks; `workflow_dispatch` solo lo ejecutan colaboradores.
- Las muestras reales de la API (`docs/api-cne/`) no se versionan: incluyen el conjunto completo de datos y un token. El fixture versionado (`tests/fixtures/`) es una muestra mínima con `razon_social` redactada.

## 11. Estructura del repositorio

```
combus-cl/
├── pyproject.toml
├── .python-version             # 3.13
├── uv.lock
├── .env.example
├── docker-compose.yml          # Postgres + PostGIS local
├── db/
│   ├── schema.sql              # única definición de la estructura
│   ├── prerequisites.sql       # schema combus y PostGIS (requieren privilegios)
│   ├── bootstrap.sql           # prerrequisitos + rol combus_ingest (administrador, repetible)
│   ├── seed.sql                # catálogo fuel_type
│   └── migrations/             # cambios posteriores al primer despliegue
├── src/combus/
│   ├── cli.py                  # Typer: ingest, health, migrate
│   ├── migrate.py              # aplica schema.sql, seed.sql y db/migrations/
│   ├── health.py               # chequeo de salud (§9)
│   ├── ingest.py               # orquesta una corrida
│   ├── guards.py               # guardas de sanidad (§8)
│   ├── config.py               # pydantic-settings
│   ├── cne/
│   │   ├── client.py           # login, token, GET, reintentos
│   │   └── models.py           # modelos pydantic del contrato y parse_stations
│   ├── normalize.py            # contrato → filas (funciones puras)
│   ├── load.py                 # staging + upserts idempotentes
│   ├── runs.py                 # ingestion_run / ingestion_error
│   └── db.py                   # conexión psycopg
├── tests/
│   ├── conftest.py             # base temporal por test (TEST_DATABASE_URL)
│   ├── fixtures/               # muestra recortada y anonimizada
│   ├── test_normalize.py
│   ├── test_load.py            # contra Postgres real
│   ├── test_ingest.py          # corridas y CLI
│   └── test_guards.py          # límites de las guardas
├── .github/workflows/
│   ├── ci.yml                  # ruff + pyright + pytest + verificación de bootstrap.sql
│   ├── ingest.yml              # disparado cada hora + combus health
│   ├── health.yml              # chequeo independiente cada 3 h
│   └── backup.yml              # pg_dump semanal a bucket privado, con restauración de prueba
├── scheduler/                  # Worker de Cloudflare que dispara ingest.yml
└── docs/                       # design/technical-design.md y operations.md
```

**Preparado para crecer:** cuando exista una API o un frontend, se agrega `src/combus/api/` con FastAPI leyendo las mismas tablas, o se expone una vista dedicada por la Data API de Supabase con RLS de solo lectura. No se requiere cambiar el pipeline.

## 12. Pruebas y CI

| Nivel | Qué cubre | Cómo |
|---|---|---|
| Unitarias | Normalización: prefijo `A`, `SI/NO`, trim, fechas en zona Chile, precios inválidos | `pytest` con fixtures |
| Contrato | Una muestra del payload valida contra los modelos pydantic | `pytest` |
| Integración | Idempotencia, historial, desactivación y guardas; aplica `db/schema.sql` y `db/seed.sql` | `pytest` + Postgres con PostGIS real (service container en Actions; **sin** mocks de base) |
| Cliente HTTP | Reintentos, relogin con 401, timeouts | `respx` |

CI en cada PR: `ruff check`, `ruff format --check`, `pyright` (modo estricto), `pytest` y la ejecución repetida de `db/bootstrap.sql`. `ingest.yml` usa `concurrency` (sin cancelar la corrida en curso) y `timeout-minutes: 10`; los workflows se validan con `actionlint`.

## 13. Programación y despliegue

- **Frecuencia inicial: cada hora** (`crons = ["7 * * * *"]` en `scheduler/wrangler.toml`). Es configurable; si el CNE actualiza con menos frecuencia, el corto circuito por hash hace que las corridas redundantes sean casi gratis.
- **Programador externo**: el `schedule` de GitHub ejecutó solo 48 de unas 271 corridas horarias (mediana entre corridas: 5,8 h), así que `ingest.yml` se dispara por `workflow_dispatch` desde un Worker (`scheduler/`), con un token limitado a este repositorio y al permiso Actions. `health.yml` y `backup.yml` siguen con `schedule`: toleran retrasos y Health vigila al Worker de forma independiente. GitHub los desactiva tras 60 días sin actividad en el repositorio.
- **Estructura de la base**: `combus migrate` deja la base al día en una sola transacción, con un lock consultivo contra ejecuciones simultáneas.
  - *Base vacía*: aplica `db/schema.sql` (siempre el estado final) y marca como aplicadas todas las migraciones existentes, porque ya están reflejadas en él. `schema.sql` contiene solo estructura: el schema `combus` y PostGIS (`db/prerequisites.sql`) requieren privilegios, así que o los deja listos `db/bootstrap.sql` (producción) o `migrate` los crea si faltan y corre como administrador (local, CI).
  - *Base inicializada*: aplica en orden las migraciones numeradas pendientes de `db/migrations/`, registradas en `schema_migration`. Si una falla, se revierte todo.
  - En ambos casos aplica `db/seed.sql`, que es idempotente.
  - Cada cambio de estructura es un archivo numerado nuevo **y** la actualización de `db/schema.sql` al estado final.
  - **Roles**: un administrador ejecuta `db/bootstrap.sql` una sola vez (repetible; sirve también para rotar la contraseña). Crea los prerrequisitos y el rol `combus_ingest`, con `USAGE` sobre `extensions` y `USAGE, CREATE` sobre `combus`. Desde entonces `combus migrate` e `ingest` corren con ese rol.
  - Un `CREATE SCHEMA IF NOT EXISTS` exige permiso `CREATE` sobre la base aunque el schema ya exista, por eso esas sentencias no viven en `schema.sql`.
- **Plan de Supabase: gratuito.** Condiciones a verificar al crear el proyecto, porque pueden cambiar: pausa por inactividad (la corrida horaria genera actividad), cuota de almacenamiento (el historial crece ~106 mil filas al año, muy por debajo de la cuota esperada) y límites de conexiones (por eso se usa el pooler en modo sesión, §5.5).
- **Respaldos**: se asume que el plan gratuito **no incluye respaldos automáticos** (a verificar). Como el historial no es regenerable, el respaldo externo es **obligatorio**: `backup.yml` hace un `pg_dump` semanal del schema `combus` (formato custom), lo **restaura en una base de prueba** con la misma receta de emergencia y solo entonces lo sube a un **bucket S3-compatible privado** (recomendado: Cloudflare R2). La retención la define una regla de ciclo de vida del bucket. El cliente `pg_dump` debe ser de versión igual o superior al servidor (`PG_CLIENT_VERSION`).
- **Interruptores**: `INGEST_ENABLED` (ingesta y health) y `BACKUP_ENABLED`. Con ellos apagados, los workflows programados no hacen nada, de modo que mergear los workflows antes de configurar secretos no genera fallos.
- **Procedimientos** (puesta en marcha, secretos, restauración, rotación de credenciales): `docs/operations.md`.
- **Medición de la frecuencia de actualización del CNE**: no hay documentación oficial. Los precios cambian por estación y de forma dispersa (en la muestra, la mediana de antigüedad es de 12 días y solo ~53 % de las estaciones tuvo una actualización en los últimos 7 días), así que el hash del payload completo rara vez se repite. Durante la primera semana de corridas horarias se mide con SQL sobre `ingestion_run`:

  ```sql
  -- cambios de precio que llegan en cada hora del día (UTC)
  SELECT extract(hour FROM started_at) AS hora, sum(prices_changed) AS cambios, count(*) AS corridas
  FROM combus.ingestion_run
  WHERE status = 'succeeded'
  GROUP BY 1 ORDER BY 1;
  ```

  Con ese resultado se decide si la frecuencia horaria se mantiene o se reduce.

## 14. Plan por fases

| Fase | Entregable | Criterio de terminado |
|---|---|---|
| **0. Base** | Repo con `pyproject`, `.python-version`, `docker-compose`, CI, `.env.example` | `uv run pytest` verde en CI |
| **1. Esquema** | `combus migrate` aplicando `db/schema.sql` y `db/seed.sql`, con tests de integración en CI | Crea todo en un Postgres limpio (en CI) y en el proyecto Supabase |
| **2. Cliente + modelos** | Login, descarga, validación de una muestra | La muestra pasa la validación; tests de reintentos |
| **3. Normalización + carga** | `combus ingest` contra Postgres local | 2.ª corrida del mismo payload = 0 cambios; 1.817 estaciones y 8.833 precios cargados |
| **4. Historial + guardas** | §5.4 y §8 | Tests de caída de volumen y de cambio de precio |
| **5. Producción** (cerrada) | `User-Agent` y `Retry-After`; `combus health`; `ingest.yml`, `health.yml` y `backup.yml`; `db/bootstrap.sql` y rol `combus_ingest`; `docs/operations.md`. *Puesta en marcha (requiere credenciales): proyecto Supabase, secretos y bucket* | 24 corridas seguidas exitosas contra Supabase y un respaldo restaurado y verificado |

## 15. Riesgos

| Riesgo | Impacto | Mitigación |
|---|---|---|
| El CNE cambia ruta, versión o campos de la API | Ingesta rota | Rutas por configuración; validación pydantic; la corrida falla ruidosamente sin escribir |
| Respuesta parcial del CNE | Desactivación masiva errónea | Guarda del 20 % (§8) |
| Credenciales de la API revocadas o con límites no documentados | Corte del servicio | Resguardos de uso responsable (§10); backoff; sin reintentos ante `401/403`; alerta por fallo |
| Precios obsoletos (hasta 2021) mostrados como vigentes | Datos engañosos aguas abajo | Vista `v_station_price` con `is_stale` |
| Pérdida de historial | Irrecuperable | Respaldo semanal obligatorio a un bucket privado, con restauración de prueba en cada ejecución (§13) |
| Repositorio público: logs y artifacts visibles | Exposición de datos de conexión o redistribución de datos | Errores de conexión sanitizados; respaldos fuera de Actions; muestras reales no versionadas (§10) |
| El plan gratuito de Supabase pausa proyectos inactivos y tiene cuotas | Corte de la base | La ingesta horaria genera actividad; verificar condiciones vigentes al crear el proyecto y vigilar el tamaño |
| Cron de Actions impuntual | Corridas omitidas durante horas | Ingest se dispara desde Cloudflare; Health y Backup toleran el retraso |
| Token del programador vencido o Worker caído | La ingesta se detiene sin corridas fallidas | `health.yml` alerta; renovación en `docs/operations.md` |

## 16. Decisiones sobre las preguntas abiertas

| Pregunta | Decisión |
|---|---|
| **Frecuencia real de actualización del CNE** | No hay documentación oficial ni forma de saberlo de antemano. Se **mide en las primeras corridas** (consulta en §13) y se ajusta la frecuencia. Mientras tanto, cada hora |
| **Términos de uso de la API del CNE** | No hay información oficial. Se adoptan los **resguardos de §10** (tráfico mínimo, `User-Agent`, `Retry-After`, sin redistribución) hasta aclararlos |
| **Plan de Supabase** | **Gratuito.** Implicaciones en §13 y §15 (pausa por inactividad, cuotas y respaldo externo obligatorio) |
| **Umbral de obsolescencia (`is_stale`)** | **30 días.** Con la muestra real marca ~2 % de los precios (174 de 8.833), justo después del ritmo habitual de actualización (percentil 90 = 26 días). 7 o 15 días marcarían entre 17 % y 79 % de precios normales; 90 días dejaría pasar casos dudosos |
| **Precios atípicos** | La muestra trae 11 precios fuera de lo esperable (`1`, `62`, `11495`, `99999,999`). Se cargan tal cual: no se valida un rango por combustible. Si más adelante molestan aguas abajo, se pueden filtrar en consulta o rehacer esta decisión |
| **Permisos del rol `combus_ingest`** | Es propietario de las tablas, sin privilegios elevados. Lo prepara `db/bootstrap.sql` (§13) y lo verifica `test_roles.py` |
| **Destino de los respaldos** | Bucket S3-compatible **privado**, no artifacts de Actions (el repositorio es público). Recomendado: Cloudflare R2 |

**Puesta en marcha: completada** (fase 5 cerrada el 2026-12-29). Entre el 16 y el 28 de diciembre hubo 48 corridas programadas y 1 manual seguidas sin fallas contra Supabase, y los respaldos se restauraron y verificaron antes de subirse al bucket.
