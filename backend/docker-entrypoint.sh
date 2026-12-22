#!/usr/bin/env bash
set -euo pipefail

/app/docker-check-writable.sh /app/media /app/staticfiles

host="${DATABASE_HOST:-db}"
port="${DATABASE_PORT:-5432}"
user="${DATABASE_USER:-postgres}"

until pg_isready -h "$host" -p "$port" -U "$user" >/dev/null 2>&1; do
  echo "Esperant PostgreSQL ($host:$port)..."
  sleep 1
done

python manage.py fix_document_sign_migration_history
python manage.py migrate --noinput
python manage.py run_pending_scripts
# Avisa si la configuració d'estats de pagaments és incompleta: no ha d'aturar l'arrencada.
python manage.py check_status_config || true
# Data real del desplegament al client (no la del build): no ha d'aturar l'arrencada.
python manage.py record_deploy || true
if [ "${COLLECTSTATIC_ON_STARTUP:-1}" = "1" ]; then
  python manage.py collectstatic --noinput
fi
python manage.py compilemessages
exec "$@"
