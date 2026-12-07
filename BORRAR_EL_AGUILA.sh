#!/bin/bash
# Borra la imagen fallida 22661_El Aguila_Pri_2026_Ortomosaico.tiff (planemdp, failed, 12/11 12:59 UTC)
# y su job raster_ingest fallido, vía endpoint superadmin. Luego verifica.
set -e
cd "$(dirname "$0")"
CID=$(tr -d '[:space:]' < .claude/clerk_id.txt)
API=https://timbermap-api-tjrp7tcqaa-uc.a.run.app
IMG=d364fbb4-1897-41d1-9241-2100975d43a4

echo "== Borrando $IMG"
curl -s -X DELETE -H "x-clerk-id: $CID" "$API/superadmin/images/$IMG"; echo

echo "== Verificación (debe decir 0):"
curl -s -H "x-clerk-id: $CID" "$API/superadmin/images?limit=5000" | grep -o "$IMG" | wc -l
echo "== Objetos GCS restantes (debe estar vacío):"
gsutil ls "gs://*/users/user_3J8YkFktihrLgspHdS8l0N0ObZI/**${IMG}*" 2>&1 || true
