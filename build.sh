#!/usr/bin/env bash
# Comando de build no Render. Se uma etapa falhar, a publicação para aqui
# e a versão anterior continua no ar.
set -o errexit

pip install -r requirements.txt
python manage.py collectstatic --no-input
python manage.py migrate --no-input

DEMO="${DEMO:-}"
DEMO="${DEMO//[[:space:]]/}"  # como em base/settings.py
if [ "${DEMO,,}" = "true" ]; then
  python manage.py semear_demo
fi
