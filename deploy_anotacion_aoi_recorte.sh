#!/bin/bash
# ============================================================
# deploy_anotacion_aoi_recorte.sh — arreglo "Task size too large" (2026-11-30)
#  · API (annotation_round.py): al encolar el recorte de una celda lista y el
#    armado de la descarga, el AOI se recorta a la zona de las celdas (+30 m)
#    y se simplifica si sigue grande. Antes un AOI muy detallado (Los
#    Charabones) superaba el tamaño máximo de tarea de Cloud Tasks.
#  · Solo cambia la API. El raster-worker no cambia.
# Después del deploy: abrir el visor de la ronda y tocar "Reintentar".
# Volver atrás: copiar _archivo/_backup_anotacion_aoi_recorte_20261130/annotation_round.py
# a apps/api/ y correr este script.
# ============================================================
set -e
export CLOUDSDK_CORE_ACCOUNT=sebastian@timbermap.com
export CLOUDSDK_CORE_PROJECT=timbermap-prod
ROOT="$(cd "$(dirname "$0")" && pwd)"
(cd "$ROOT/apps/api" && bash deploy_api.sh)
echo "Listo ✓  Ahora en el visor de la ronda tocá 'Reintentar' para rehacer los recortes con error."
