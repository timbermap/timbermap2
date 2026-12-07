#!/bin/bash
# ============================================================
# deploy_anotacion_etapa2c.sh — descarga sin celdas de borde + emparejamiento a 1,0 m
#  · API: la descarga de ronda (QGIS y npy) excluye las celdas listas con
#    < 50 % de su área dentro del AOI (MIN_AOI_FRACTION_EXPORT); el detalle
#    de ronda informa la fracción por celda y cuántas se excluyen.
#    P/R/F1 con una sola constante MATCH_DIST_M = 1,0 m (antes 1,5); las
#    métricas guardadas con otra distancia se recalculan solas al abrir el
#    visor de la ronda (idempotente).
#  · Web: visor muestra "emparejamiento a X m" y marca las celdas que no
#    entran en la descarga.
# El raster-worker NO cambió (el filtro se hace en la API).
# Requiere que la etapa 2 (y 2b) ya estén desplegadas. Ver CAMBIOS_anotacion_etapa2.md.
# ============================================================
set -e
export CLOUDSDK_CORE_ACCOUNT=sebastian@timbermap.com
export CLOUDSDK_CORE_PROJECT=timbermap-prod
ROOT="$(cd "$(dirname "$0")" && pwd)"

read -r -p "¿Ya están desplegadas la etapa 2 y la 2b (deploy_anotacion_etapa2.sh / 2b.sh, ahora en _archivo/)? (si/no) " RESP
if [ "$RESP" != "si" ]; then
  echo "Primero la etapa 2: mv _archivo/deploy_anotacion_etapa2.sh . && ./deploy_anotacion_etapa2.sh (ya incluye la 2b)."
  echo "Después volvé a correr este script."
  exit 1
fi

echo "→ 1/2 API"
(cd "$ROOT/apps/api" && bash deploy_api.sh)

echo "→ 2/2 Web"
(cd "$ROOT/apps/web" && bash deploy_web.sh)

echo "Listo ✓  Probar: abrir el visor de una ronda → título 'emparejamiento a 1 m'; las celdas de borde (<50 % en el AOI) dicen 'no entra en la descarga'."
