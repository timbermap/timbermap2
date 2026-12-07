#!/bin/bash
# ============================================================
# deploy_anotacion_capas_ref.sh — capas de referencia en anotación (2026-11-27)
#  · API (annotation.py): GET /annotation/reference-vectors, tiles MVT
#    /annotation/jobs/{job}/ref-vectors/{vector}/{z}/{x}/{y} y
#    POST /annotation/jobs/{job}/discard-in-polygon (dry_run para contar).
#  · Web (AnnotationMode.tsx): sección "Capas de referencia" en la vista
#    general; vectores entre la imagen y la grilla; "Descartar celdas…".
# Sin cambios de base de datos. Ver CAMBIOS_anotacion_capas_ref.md.
# Volver atrás: copiar _archivo/_backup_anotacion_capas_ref_20261127/* a su
# lugar y correr este mismo script.
# ============================================================
set -e
export CLOUDSDK_CORE_ACCOUNT=sebastian@timbermap.com
export CLOUDSDK_CORE_PROJECT=timbermap-prod
ROOT="$(cd "$(dirname "$0")" && pwd)"

echo "→ 1/2 API"
(cd "$ROOT/apps/api" && bash deploy_api.sh)

echo "→ 2/2 Web"
(cd "$ROOT/apps/web" && bash deploy_web.sh)

echo "Listo ✓  Probar: Anotación → abrir un job → 'Capas de referencia' → prender un vector."
