#!/usr/bin/env bash
# Lanza UN job de "Conteo 12 Meses MdP Previo" (9892fc03) DESDE LA CUENTA DE SEBAS sobre una imagen de otra cuenta
# (por defecto planemdp), con la misma imagen y el mismo AOI que el último job del 008 sobre esa imagen.
# Mismo mecanismo que models/011_conteo_adultos_mdp/CREAR_Y_CORRER.sh (POST /jobs/run-model con el clerk_id de Sebas).
#
# Uso:  bash CORRER_EN_IMAGEN_CLIENTE.sh [texto_imagen] [--cuenta planemdp] [--incluir-ii] [--si] [--reprocesar-008]
#   texto_imagen      parte del nombre del archivo (default "Ingral"; excluye "Ingral II" salvo --incluir-ii)
#   --sin-aoi         corre Previo sobre la IMAGEN COMPLETA (ignora el AOI del job de 008)
#   --si              no pregunta (elige la imagen con el job de 008 más reciente)
#   --reprocesar-008  ADEMÁS lanza reprocess-detection del último job de 008 (para que quede con el umbral actual).
#                     OJO: ese job nuevo queda a nombre del DUEÑO del job original (el cliente) y SÍ lo ve el cliente.
# Qué ve el cliente: el job del modelo Previo queda con owner = Sebas; GET /jobs/{clerk_id} (main.py:814) filtra por
# j.owner_id, así que NO aparece en la cuenta del cliente. Solo el --reprocesar-008 crea algo visible para el cliente.
set -euo pipefail
cd "$(dirname "$0")"
API=https://timbermap-api-tjrp7tcqaa-uc.a.run.app
C=$(cat ../../.claude/clerk_id.txt)               # clerk_id de sebastian@timbermap.com
M008=dfa7c522-faf0-465d-bf8a-ba585c66eaf1
MPREVIO=9892fc03-b343-4461-a84e-4f2868a8ba70
TXT=Ingral; CUENTA=planemdp; INC_II=0; SI=0; REP=0; SIN_AOI=0
while [ $# -gt 0 ]; do
  case "$1" in
    --cuenta) CUENTA=$2; shift ;;
    --incluir-ii) INC_II=1 ;;
    --si) SI=1 ;;
    --reprocesar-008) REP=1 ;;
    --sin-aoi) SIN_AOI=1 ;;
    *) TXT=$1 ;;
  esac; shift
done
OUT=salida_correr_$(date +%Y%m%d_%H%M%S).txt
TMP=$(mktemp -d)

echo "1) Imágenes con '$TXT' en cuentas que contienen '$CUENTA'"
curl -sf "$API/superadmin/images?limit=2000" -H "x-clerk-id: $C" > "$TMP/imgs.json"
python3 - "$TMP" "$TXT" "$CUENTA" "$INC_II" <<'PY'
import json, sys, re
tmp, txt, cuenta, inc_ii = sys.argv[1], sys.argv[2].lower(), sys.argv[3].lower(), sys.argv[4] == '1'
imgs = json.load(open(tmp + '/imgs.json'))['images']
def es_ii(n): return re.search(r'ingral[ _]ii', n.lower()) is not None
sel = [i for i in imgs if txt in i['filename'].lower()
       and cuenta in ((i.get('email') or '') + ' ' + (i.get('username') or '')).lower()
       and (inc_ii or not es_ii(i['filename']))]
json.dump(sel, open(tmp + '/sel.json', 'w'))
for k, i in enumerate(sel):
    print('  [%d] %s  %s  %s  %s ha  dueño=%s' % (k, i['id'], i['created_at'][:16], i['filename'], i.get('area_ha'), i.get('email') or i.get('username')))
if not sel:
    sys.exit('  No hay coincidencias.')
PY

echo "2) Jobs del 008 sobre esas imágenes (en la cuenta del dueño)"
python3 - "$TMP" <<'PY' > "$TMP/clerks.txt"
import json, sys
print('\n'.join(sorted(set(i['clerk_id'] for i in json.load(open(sys.argv[1] + '/sel.json'))))))
PY
: > "$TMP/jobs.json.list"
while read -r CK; do curl -sf "$API/jobs/$CK" > "$TMP/jobs_$CK.json"; echo "$TMP/jobs_$CK.json" >> "$TMP/jobs.json.list"; done < "$TMP/clerks.txt"
python3 - "$TMP" "$M008" <<'PY'
import json, sys
tmp, m008 = sys.argv[1], sys.argv[2]
sel = {i['id']: i for i in json.load(open(tmp + '/sel.json'))}
jobs = []
for p in open(tmp + '/jobs.json.list').read().split():
    jobs += json.load(open(p))['jobs']
js = [j for j in jobs if str(j.get('model_id')) == m008 and str(j.get('input_image_id')) in sel]
js.sort(key=lambda j: j['created_at'], reverse=True)
for k, j in enumerate(js):
    s = j.get('summary') or {}
    print('  [%d] job %s  %s  %-9s imagen=%s  AOI=%s (%s)  conteo=%s%s' % (
        k, j['id'], j['created_at'][:16], j['status'], sel[str(j['input_image_id'])]['filename'],
        j.get('vector_filename'), j.get('input_vector_id'), s.get('count'),
        '  (reprocesado de %s)' % s['reprocessed_from_job'] if s.get('reprocessed_from_job') else ''))
json.dump(js, open(tmp + '/js.json', 'w'))
if not js:
    print('  (no hay jobs del 008 sobre estas imágenes)')
PY

ELEGIDO=0
if [ "$SI" = 0 ]; then
  read -r -p "¿Qué job del 008 usar como referencia (imagen + AOI)? [0 = el más reciente completado] " E
  ELEGIDO=${E:-0}
fi
python3 - "$TMP" "$ELEGIDO" <<'PY' > "$TMP/elegido.env"
import json, sys
js = json.load(open(sys.argv[1] + '/js.json'))
if not js:
    sel = json.load(open(sys.argv[1] + '/sel.json'))
    if len(sel) != 1: sys.exit('Sin jobs del 008 y mas de una imagen: elegir la imagen a mano.')
    print('IMG=%s\nVEC=\nREF=\nCNT=' % sel[0]['id']); sys.exit()
k = int(sys.argv[2])
if k == 0:
    ok = [j for j in js if j['status'] == 'completed']
    j = ok[0] if ok else js[0]
else:
    j = js[k]
print('IMG=%s\nVEC=%s\nREF=%s\nCNT=%s\nFECHA=%s' % (j['input_image_id'], j.get('input_vector_id') or '', j['id'],
      (j.get('summary') or {}).get('count'), j['created_at']))
PY
# shellcheck disable=SC1090
source "$TMP/elegido.env"
REF_VEC=${VEC:-}
[ "$SIN_AOI" = 1 ] && VEC=
echo "Referencia 008: job=${REF:-ninguno} (${FECHA:-}) conteo=${CNT:-?}  imagen=$IMG  AOI del 008=${REF_VEC:-ninguno}"
echo "Previo va a correr con AOI=${VEC:-NINGUNO (imagen completa)}"
if [ "$SI" = 0 ]; then read -r -p "¿Lanzar el job de 'Conteo 12 Meses MdP Previo' desde tu cuenta? [y/N] " R; [ "$R" = y ] || [ "$R" = Y ] || { echo Cancelado; exit 0; }; fi

echo "3) Lanzar job Previo (dueño = Sebas)"
if [ -n "${VEC:-}" ]; then BODY="{\"clerk_id\":\"$C\",\"model_id\":\"$MPREVIO\",\"image_id\":\"$IMG\",\"vector_id\":\"$VEC\"}"
else BODY="{\"clerk_id\":\"$C\",\"model_id\":\"$MPREVIO\",\"image_id\":\"$IMG\"}"; fi
JOB=$(curl -sf -X POST "$API/jobs/run-model" -H "content-type: application/json" -d "$BODY")
echo "  $JOB"
{ echo "referencia_008 job=${REF:-} fecha=${FECHA:-} conteo=${CNT:-} imagen=$IMG aoi_008=${REF_VEC:-} aoi_previo=${VEC:-ninguno}"; echo "previo $JOB"; } >> "$OUT"

if [ "$REP" = 1 ] && [ -n "${REF:-}" ]; then
  echo "4) reprocess-detection del job 008 $REF (crea un job NUEVO a nombre del CLIENTE, visible en su cuenta)"
  [ "$SI" = 1 ] || { read -r -p "¿Seguro? [y/N] " R; [ "$R" = y ] || [ "$R" = Y ] || { echo "No reprocesado"; REP=0; }; }
  if [ "$REP" = 1 ]; then
    RJ=$(curl -sf -X POST "$API/superadmin/jobs/$REF/reprocess-detection" -H "x-clerk-id: $C")
    echo "  $RJ"; echo "reprocess_008 $RJ" >> "$OUT"
  fi
fi
rm -rf "$TMP"
echo "Listo. Ids en models/012_conteo_12_meses_mdp_previo/$OUT"
