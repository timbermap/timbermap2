#!/bin/bash
# ============================================================
# CREAR_BUCKET_TRAINING.sh — bucket de muestras/descargas de anotación (etapa 2)
# gs://timbermap-training en timbermap-prod (us-central1), acceso uniforme,
# versionado, ciclo de vida (versiones viejas 30 días; tmp/ 7 días) y permiso
# objectAdmin para las cuentas de servicio REALES de la API y el raster-worker.
# Correr UNA vez, antes de deploy_anotacion_etapa2.sh. Idempotente.
# ============================================================
set -e
ACCOUNT=sebastian@timbermap.com
PROJECT=timbermap-prod
REGION=us-central1
BUCKET=timbermap-training
G="gcloud --account=${ACCOUNT} --project=${PROJECT}"

if ! $G storage buckets describe "gs://${BUCKET}" >/dev/null 2>&1; then
  echo "→ Creando gs://${BUCKET}"
  $G storage buckets create "gs://${BUCKET}" --location="${REGION}" --uniform-bucket-level-access --public-access-prevention
else
  echo "→ gs://${BUCKET} ya existe"
fi

echo "→ Versionado"
$G storage buckets update "gs://${BUCKET}" --versioning

echo "→ Ciclo de vida"
LC=$(mktemp)
cat > "$LC" <<'JSON'
{"rule": [
  {"action": {"type": "Delete"}, "condition": {"isLive": false, "daysSinceNoncurrentTime": 30}},
  {"action": {"type": "Delete"}, "condition": {"age": 7, "matchesPrefix": ["tmp/"]}}
]}
JSON
$G storage buckets update "gs://${BUCKET}" --lifecycle-file="$LC"
rm -f "$LC"

echo "→ Permisos (cuenta de servicio de cada servicio de Cloud Run)"
NUM=$($G projects describe "${PROJECT}" --format='value(projectNumber)')
for SVC in timbermap-api timbermap-raster-worker; do
  SA=$($G run services describe "$SVC" --region "${REGION}" --format='value(spec.template.spec.serviceAccountName)' 2>/dev/null || true)
  SA=${SA:-${NUM}-compute@developer.gserviceaccount.com}
  echo "   ${SVC} → ${SA}"
  $G storage buckets add-iam-policy-binding "gs://${BUCKET}" --member="serviceAccount:${SA}" --role="roles/storage.objectAdmin" >/dev/null
done
# La API firma URLs de descarga con su cuenta: necesita poder firmar (ya lo
# hace para timbermap-data, así que no se agrega nada más acá).

echo "Listo ✓  gs://${BUCKET}"
$G storage buckets describe "gs://${BUCKET}" --format="yaml(name,location,versioning_enabled,uniform_bucket_level_access,lifecycle_config)"
