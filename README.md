# combusCL

Pipeline de datos que ingesta estaciones de servicio y precios de combustible del CNE hacia PostgreSQL (Supabase), con historial de precios.

Diseño técnico: [`docs/design/technical-design.md`](docs/design/technical-design.md). Puesta en marcha, secretos, respaldos y restauración: [`docs/operations.md`](docs/operations.md).

## Desarrollo local

```bash
cp .env.example .env        # completar credenciales
docker compose up -d        # Postgres + PostGIS en localhost:5433
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run pyright
```

## Uso

```bash
uv run combus migrate              # crea o actualiza la estructura de la base
uv run combus ingest               # descarga del CNE y carga en la base
uv run combus ingest --reprocess   # procesa aunque el payload no haya cambiado
uv run combus ingest --force       # omite las guardas de sanidad (cierre masivo legítimo)
uv run combus health               # falla si la última corrida exitosa tiene más de 3 h
```

Los tests de integración necesitan `TEST_DATABASE_URL` (ver `.env.example`).
