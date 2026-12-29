# combusCL

Pipeline de ingesta de estaciones y precios de combustible del CNE hacia PostgreSQL (Supabase). Diseño: `docs/design/technical-design.md`. La estructura de datos vive solo en `db/schema.sql`.

## Verificaciones obligatorias

Después de **cada** cambio de código (implementar, modificar o corregir), antes de dar el trabajo por terminado o de commitear, ejecutar las tres y dejarlas en verde:

```bash
uv run ruff check . && uv run ruff format --check .   # lint y formato
uv run pyright                                         # tipado estático (strict)
TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5433/postgres uv run pytest   # tests
```

- Los tests de integración necesitan Postgres: `docker compose up -d --wait`. Sin `TEST_DATABASE_URL` se omiten en local (y fallan en CI), así que una corrida con tests omitidos **no** cuenta como verificada.
- No silenciar errores de tipado con `# pyright: ignore` salvo que sea una limitación real de la herramienta; en ese caso, usar la regla específica y comentar el motivo.
- CI ejecuta las mismas verificaciones en cada PR.

## Convenciones

- Python 3.13, gestión con `uv`. Commits convencionales; ramas `feat/`, `fix/`, `chore/`, `docs/`.
- `docs/api-cne/` se mantiene local: no se commitea ni se ignora. Stagear siempre por ruta, nunca `git add .` / `-A`.
