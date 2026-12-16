# combusCL

Pipeline de datos que ingesta estaciones de servicio y precios de combustible del CNE hacia PostgreSQL (Supabase), con historial de precios.

Diseño técnico: [`docs/design/technical-design.md`](docs/design/technical-design.md).

## Desarrollo local

```bash
cp .env.example .env        # completar credenciales
docker compose up -d        # Postgres + PostGIS en localhost:5433
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run pyright
```
