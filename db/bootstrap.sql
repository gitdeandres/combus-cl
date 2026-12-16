-- Preparación ejecutada por un administrador (en Supabase: el rol `postgres`). Es repetible:
-- volver a ejecutarla no rompe nada y sirve para rotar la contraseña del rol.
--
-- Crea los prerrequisitos privilegiados (schema `combus`, PostGIS) y el rol de la aplicación.
-- Después, `combus migrate` y `combus ingest` corren con ese rol, sin privilegios elevados:
-- las tablas que cree le pertenecen y el propietario no está sujeto a RLS.
--
--   psql "$ADMIN_DATABASE_URL" -v app_password='<contraseña>' -f db/bootstrap.sql

\ir prerequisites.sql

SELECT 'CREATE ROLE combus_ingest LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'combus_ingest') \gexec

ALTER ROLE combus_ingest PASSWORD :'app_password';

GRANT USAGE ON SCHEMA extensions TO combus_ingest;
GRANT USAGE, CREATE ON SCHEMA combus TO combus_ingest;
