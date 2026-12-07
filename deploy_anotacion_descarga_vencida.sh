#!/bin/bash
# deploy_anotacion_descarga_vencida.sh — (2026-11-30) el visor ya no da el link
# de un zip vencido (>7 días) ni de uno armado antes de reabrir/volver a cerrar
# la ronda: ofrece generar la descarga de nuevo. Solo API.
set -e
export CLOUDSDK_CORE_ACCOUNT=sebastian@timbermap.com
export CLOUDSDK_CORE_PROJECT=timbermap-prod
ROOT="$(cd "$(dirname "$0")" && pwd)"
(cd "$ROOT/apps/api" && bash deploy_api.sh)
echo "Listo ✓  Recargá el visor de la ronda: la descarga QGIS/npy debería ofrecer 'Generar'."
