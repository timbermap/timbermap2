#!/usr/bin/env bash
# Crea en prod el modelo PRIVADO "Conteo 12 Meses MdP Previo" (solo sebastian@timbermap.com), con la MISMA
# config que 008 (pipeline_type, inference_config, phase2_config, GSD, bandas, output_types, leídos del 008 por la API)
# + phase2_config.watershed_threshold = 64, y sube weights/means/stds de 02_weights/ a gs://timbermap-data/models/<nuevo uuid>/.
# NO corre jobs (se corren desde la app). NO toca el 008 (solo lo lee).
# Uso:  bash models/012_conteo_12_meses_mdp_previo/CREAR_MODELO.sh
set -euo pipefail
cd "$(dirname "$0")"
API=https://timbermap-api-tjrp7tcqaa-uc.a.run.app
C=$(cat ../../.claude/clerk_id.txt)               # clerk_id de sebastian@timbermap.com
SEBAS_UID=1ebc6acb-fcfc-4dd3-a798-2f038245811c
M008=dfa7c522-faf0-465d-bf8a-ba585c66eaf1
SLUG=conteo-12-meses-mdp-previo
H=(-H "x-clerk-id: $C" -H "content-type: application/json")
OUT=salida_crear_modelo.txt; : > "$OUT"
for f in weights.h5 means.npy stds.npy; do test -s 02_weights/$f || { echo "Falta 02_weights/$f (correr TRAER_V5.sh)"; exit 1; }; done

echo "0) ¿Ya existe el slug?"
if curl -sf "$API/superadmin/models" -H "x-clerk-id: $C" | python3 -c "
import json,sys; d=json.load(sys.stdin); ms=d['models'] if isinstance(d,dict) and 'models' in d else d
sys.exit(0 if any(m.get('slug')=='$SLUG' for m in ms) else 1)"; then
  echo "ABORTO: ya existe un modelo con slug $SLUG"; exit 1
fi

echo "1) Leer config del 008"
curl -sf "$API/superadmin/models/$M008" -H "x-clerk-id: $C" > config_008_leida.json
BODY=$(python3 - <<'PY'
import json
m = json.load(open('config_008_leida.json'))
p2 = dict(m.get('phase2_config') or {}); p2['watershed_threshold'] = 64
crear = dict(name='Conteo 12 Meses MdP Previo', slug='conteo-12-meses-mdp-previo',
             description='Prueba interna: 008 con pesos v5 (fine-tune ronda 1, 2026-11-30) y detector umbral 64. No visible para clientes.',
             pipeline_type=m['pipeline_type'], version='v5-previo', output_types=m.get('output_types') or [],
             inference_config=m.get('inference_config') or {}, phase2_config=p2,
             worker_type=m.get('worker_type') or 'ml', type=m.get('type') or 'ml')
upd = dict(is_public=False, is_free=False)
for k in ('required_gsd_cm', 'min_bands', 'image_type_note', 'required_vector_input'):
    if m.get(k) is not None: upd[k] = m[k]
print(json.dumps(dict(crear=crear, upd=upd)))
PY
)
echo "$BODY" | python3 -c "import json,sys; d=json.load(sys.stdin); print('  pipeline', d['crear']['pipeline_type'], '| inference_config', d['crear']['inference_config'], '| phase2_config', d['crear']['phase2_config'], '| upd', d['upd'])" | tee -a "$OUT"

echo "2) Crear modelo"
MID=$(echo "$BODY" | python3 -c "import json,sys; print(json.dumps(json.load(sys.stdin)['crear']))" \
  | curl -sf -X POST "$API/superadmin/models" "${H[@]}" -d @- | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
echo "model_id=$MID" | tee -a "$OUT"

echo "3) Privado + GSD/bandas como 008"
echo "$BODY" | python3 -c "import json,sys; print(json.dumps(json.load(sys.stdin)['upd']))" \
  | curl -sf -X PUT "$API/superadmin/models/$MID" "${H[@]}" -d @- > /dev/null

echo "4) Habilitar solo para Sebas"
curl -sf -X POST "$API/superadmin/users/$C/models/$MID" "${H[@]}" -d "{\"user_id\":\"$SEBAS_UID\"}" > /dev/null

echo "5) Subir artifacts"
for k in weights means stds; do
  f=02_weights/$k.$([ $k = weights ] && echo h5 || echo npy)
  R=$(curl -sf -X POST "$API/superadmin/models/$MID/artifacts/upload-url?artifact_key=$k&filename=$(basename $f)" "${H[@]}")
  URL=$(echo "$R" | python3 -c "import json,sys; print(json.load(sys.stdin)['url'])")
  GP=$(echo "$R" | python3 -c "import json,sys; print(json.load(sys.stdin)['gcs_path'])")
  curl -sf -X PUT -H "content-type: application/octet-stream" --upload-file "$f" "$URL" > /dev/null
  SZ=$(stat -f%z "$f"); MD5=$(md5 -q "$f")
  curl -sf -X POST "$API/superadmin/models/$MID/artifacts/confirm" "${H[@]}" \
    -d "{\"artifact_key\":\"$k\",\"gcs_path\":\"$GP\",\"file_size\":$SZ,\"checksum\":\"$MD5\"}" > /dev/null
  echo "  $k -> gs://timbermap-data/$GP ($SZ bytes, md5 $MD5)" | tee -a "$OUT"
done

echo "6) Verificar"
curl -sf "$API/superadmin/models/$MID" -H "x-clerk-id: $C" | python3 -c "
import json,sys; m=json.load(sys.stdin)
print('  ', m['name'], '| public', m.get('is_public'), '| phase2', m.get('phase2_config'), '| artifacts', [a.get('artifact_key') for a in m.get('artifacts',[])], '| users', len(m.get('users',[])))" | tee -a "$OUT"
echo "Listo. Correlo desde la app (Procesar imagen -> 'Conteo 12 Meses MdP Previo'). Salida en models/012_conteo_12_meses_mdp_previo/$OUT"
echo "Para sacarlo: Superadmin -> Modelos -> desactivar (DELETE /superadmin/models/$MID = is_active false)."
