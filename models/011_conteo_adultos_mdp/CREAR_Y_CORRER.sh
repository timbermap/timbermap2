#!/usr/bin/env bash
# Crea el modelo "Conteo Adultos MdP (prueba)" en prod (privado, solo para sebastian@timbermap.com),
# sube weights/means/stds a gs://timbermap-data/models/<nuevo uuid>/ y lanza UN job sobre
# Selva Grande (imagen de planemdp) con su AOI, con la cuenta de Sebas como dueña.
# Uso:  bash models/011_conteo_adultos_mdp/CREAR_Y_CORRER.sh
set -euo pipefail
cd "$(dirname "$0")"
API=https://timbermap-api-tjrp7tcqaa-uc.a.run.app
C=$(cat ../../.claude/clerk_id.txt)               # clerk_id de sebastian@timbermap.com
SEBAS_UID=1ebc6acb-fcfc-4dd3-a798-2f038245811c
IMAGE_ID=3151d92c-2fa1-464f-8143-d8b3669fe9a7     # 36204_Selva Grande_Pri_2026_Ortomosaico.tiff
VECTOR_ID=bbe5eaa9-aa68-4f3e-b961-dce27a819312    # SelvaGrande.zip (AOI, 206.9 ha)
H=(-H "x-clerk-id: $C" -H "content-type: application/json")
OUT=salida_crear_y_correr.txt; : > "$OUT"
j() { python3 -c "import json,sys; print(json.load(sys.stdin)$1)"; }

echo "1) Crear modelo"
MID=$(curl -sf -X POST "$API/superadmin/models" "${H[@]}" -d '{
  "name":"Conteo Adultos MdP (prueba)","slug":"conteo-adultos-mdp-prueba",
  "description":"Prueba interna: conteo de árboles adultos MdP (model_adulto.h5, 2022). No visible para clientes.",
  "pipeline_type":"blob_detection","version":"1.0","output_types":["geojson","shapefile","vector_tiles"],
  "inference_config":{},"phase2_config":{},"worker_type":"ml","type":"ml"}' | j "['id']")
echo "model_id=$MID" | tee -a "$OUT"

echo "2) Config igual a 008 + privado"
curl -sf -X PUT "$API/superadmin/models/$MID" "${H[@]}" -d '{"required_gsd_cm":10,"min_bands":3,
  "image_type_note":"RGB aerial or satellite orthomosaic","is_public":false,"is_free":false}' > /dev/null

echo "3) Habilitar solo para Sebas"
curl -sf -X POST "$API/superadmin/users/$C/models/$MID" "${H[@]}" -d "{\"user_id\":\"$SEBAS_UID\"}" > /dev/null

echo "4) Subir artifacts"
for k in weights means stds; do
  f=02_weights/$k.$([ $k = weights ] && echo h5 || echo npy)
  R=$(curl -sf -X POST "$API/superadmin/models/$MID/artifacts/upload-url?artifact_key=$k&filename=$(basename $f)" "${H[@]}")
  URL=$(echo "$R" | j "['url']"); GP=$(echo "$R" | j "['gcs_path']")
  curl -sf -X PUT -H "content-type: application/octet-stream" --upload-file "$f" "$URL" > /dev/null
  SZ=$(stat -f%z "$f"); MD5=$(md5 -q "$f")
  curl -sf -X POST "$API/superadmin/models/$MID/artifacts/confirm" "${H[@]}" \
    -d "{\"artifact_key\":\"$k\",\"gcs_path\":\"$GP\",\"file_size\":$SZ,\"checksum\":\"$MD5\"}" > /dev/null
  echo "  $k -> gs://timbermap-data/$GP ($SZ bytes, md5 $MD5)" | tee -a "$OUT"
done

echo "5) Lanzar 1 job (Selva Grande + AOI)"
RUN=$(curl -s "$API/superadmin/jobs?status=running" -H "x-clerk-id: $C" | j "['jobs'].__len__()")
echo "  jobs corriendo ahora: $RUN (si hay, el nuevo queda en cola)"
JOB=$(curl -sf -X POST "$API/jobs/run-model" "${H[@]}" \
  -d "{\"clerk_id\":\"$C\",\"model_id\":\"$MID\",\"image_id\":\"$IMAGE_ID\",\"vector_id\":\"$VECTOR_ID\"}")
echo "job=$JOB" | tee -a "$OUT"
echo "Listo. Salida en models/011_conteo_adultos_mdp/$OUT"
