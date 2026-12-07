#!/bin/bash
# deploy_anotacion_npy_por_imagen.sh — (2026-11-30) la descarga npy de una ronda
# trae UN solo par input/output (_v1) con TODAS las celdas de la ronda, como un vNNN del
# servidor, + 3_train_array/imagenes_npy.csv (filas de cada imagen). Solo raster-worker.
# Volver atrás: copiar _archivo/_backup_anotacion_npy_por_imagen_20261130/annotation_samples.py
# a workers/raster/ y correr este script.
set -e
export CLOUDSDK_CORE_ACCOUNT=sebastian@timbermap.com
export CLOUDSDK_CORE_PROJECT=timbermap-prod
ROOT="$(cd "$(dirname "$0")" && pwd)"
(cd "$ROOT/workers/raster" && bash deploy_raster_worker.sh)
echo "Listo ✓  Para ver el cambio en una ronda ya descargada: volvé a generar la descarga npy."
