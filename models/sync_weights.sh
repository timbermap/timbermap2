#!/bin/bash
# ============================================================
# sync_weights.sh — push/pull a model's 02_weights/ to/from GCS
# Usage: ./sync_weights.sh push|pull <model_folder>
#   e.g. ./sync_weights.sh pull 001_conteo_copas
# ============================================================
set -e

BUCKET="timbermap-data"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

CMD="$1"
FOLDER="$2"

if [[ "$CMD" != "push" && "$CMD" != "pull" ]] || [[ -z "$FOLDER" ]]; then
  echo "Usage: $0 push|pull <model_folder>"
  echo "  e.g. $0 pull 001_conteo_copas"
  exit 1
fi

MODEL_JSON="$DIR/$FOLDER/model.json"
if [[ ! -f "$MODEL_JSON" ]]; then
  echo "No model.json found at $MODEL_JSON"
  exit 1
fi

PREFIX=$(python3 -c "import json; print(json.load(open('$MODEL_JSON'))['gcs_weights_prefix'])")
LOCAL_DIR="$DIR/$FOLDER/02_weights"
GCS_PATH="gs://$BUCKET/$PREFIX"

# Only the standard artifact names are synced — the same names production loads
# (model_artifacts rows point at models/{id}/weights.h5|means.npy|stds.npy).
# Not recursive: local 02_weights/_old/, training CSVs, .DS_Store, and GCS-side
# sample_image_*.jpg / backup_*/ are never touched. Never deletes anything.
ONLY_ARTIFACTS='^(?!(weights\.h5|weights\.pth|means\.npy|stds\.npy)$).*'

if [[ "$CMD" == "pull" ]]; then
  echo "→ Pulling $GCS_PATH → $LOCAL_DIR"
  gsutil -m rsync -x "$ONLY_ARTIFACTS" "$GCS_PATH" "$LOCAL_DIR"
else
  for f in "$LOCAL_DIR"/*.h5 "$LOCAL_DIR"/*.pth "$LOCAL_DIR"/*.npy; do
    [[ -e "$f" ]] || continue
    case "$(basename "$f")" in
      weights.h5|weights.pth|means.npy|stds.npy) ;;
      *) echo "WARNING: $(basename "$f") is not a standard artifact name — it will NOT be pushed (rename to weights.h5/means.npy/stds.npy)";;
    esac
  done
  echo "→ Pushing $LOCAL_DIR → $GCS_PATH"
  gsutil -m rsync -x "$ONLY_ARTIFACTS" "$LOCAL_DIR" "$GCS_PATH"
  echo "Reminder: restart timbermap-ml-worker afterwards — it caches weights in memory per model_id."
fi

echo "Done."
