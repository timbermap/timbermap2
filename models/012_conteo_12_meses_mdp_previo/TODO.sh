#!/usr/bin/env bash
# Trae v5 de la VM y crea el modelo de prueba (no corre jobs).  Uso: bash models/012_conteo_12_meses_mdp_previo/TODO.sh
set -euo pipefail
export CLOUDSDK_CORE_ACCOUNT=sebastian@timbermap.com
cd "$(dirname "$0")"
bash TRAER_V5.sh
bash CREAR_MODELO.sh
