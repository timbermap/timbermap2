#!/bin/bash
# ============================================================
# deploy_anotacion_descarga.sh — descarga de ronda robusta (2026-11-30)
#  · API (annotation_round.py):
#      - AOI recortado a la zona de las celdas antes de encolar (arregla
#        "400 Task size too large"; incluye deploy_anotacion_aoi_recorte.sh).
#      - Si la imagen original (o el AOI) de un job se borró, la descarga NO
#        falla: usa el recorte guardado de cada celda lista y deja afuera las
#        que no tienen recorte.
#  · Raster-worker (annotation_samples.py): arma esa parte del zip con los
#    recortes guardados y agrega EXCLUIDAS_Y_RESPALDO.txt.
# Después: visor de la ronda → "Reintentar" (miniaturas con error) y descargar.
# Volver atrás: copiar _archivo/_backup_anotacion_aoi_recorte_20261130/annotation_round.py
# y _archivo/_backup_anotacion_descarga_20261130/annotation_samples.py a su lugar y
# correr este script.
# ============================================================
set -e
export CLOUDSDK_CORE_ACCOUNT=sebastian@timbermap.com
export CLOUDSDK_CORE_PROJECT=timbermap-prod
ROOT="$(cd "$(dirname "$0")" && pwd)"

echo "→ 1/2 API"
(cd "$ROOT/apps/api" && bash deploy_api.sh)

echo "→ 2/2 Raster-worker"
(cd "$ROOT/workers/raster" && bash deploy_raster_worker.sh)

echo "Listo ✓  En el visor de la ronda: 'Reintentar' y después descargar."
