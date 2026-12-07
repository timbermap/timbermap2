#!/usr/bin/env bash
# Lanza UN job del modelo 011 (49fb8b8e) sobre Las Malvinas (imagen e11ecd47 de planemdp)
# con el AOI RODALES_Rebrote_Las_Malvinas.zip (4b21789f), dueño = cuenta de Sebas.
set -euo pipefail
cd "$(dirname "$0")"
API=https://timbermap-api-tjrp7tcqaa-uc.a.run.app
C=$(cat ../../.claude/clerk_id.txt)
curl -sf -X POST "$API/jobs/run-model" -H "content-type: application/json" \
  -d "{\"clerk_id\":\"$C\",\"model_id\":\"49fb8b8e-7d5f-4b77-8093-695cee7c3b82\",\"image_id\":\"e11ecd47-6b7a-444c-8e58-5f13983a7088\",\"vector_id\":\"4b21789f-e96f-47cd-8079-bbf400f3c38e\"}" \
  | tee salida_las_malvinas.txt
echo
