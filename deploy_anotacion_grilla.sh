#!/bin/bash
# deploy_anotacion_grilla.sh — (2026-11-30) interruptores "Grilla" (tecla G) y
# "Sugeridas" en la vista general del modo anotación. Solo web.
# Volver atrás: copiar _archivo/_backup_anotacion_grilla_20261130/AnnotationMode.tsx
# a apps/web/src/components/annotation/ y correr este script.
set -e
export CLOUDSDK_CORE_ACCOUNT=sebastian@timbermap.com
export CLOUDSDK_CORE_PROJECT=timbermap-prod
ROOT="$(cd "$(dirname "$0")" && pwd)"
(cd "$ROOT/apps/web" && bash deploy_web.sh)
echo "Listo ✓  Recargá el modo anotación: junto a 'Ver conteo del modelo' están 'Grilla' y 'Sugeridas'."
