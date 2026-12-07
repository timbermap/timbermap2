#!/usr/bin/env bash
# Baja v5 (fine-tune ronda 1, 2026-11-30) de la VM a 02_weights/ con los nombres de prod:
#   4_training_model/model_mdp_v5_ronda1_20261130_deploy.h5          -> weights.h5
#   3_train_array/normdata_meanarray_mdp_v5_ronda1_20261130.npy       -> means.npy
#   3_train_array/normdata_stdarray_mdp_v5_ronda1_20261130.npy        -> stds.npy
# Verifica md5 VM == local y que means/stds sean iguales a los de v2b. VM prendida. No pisa (aborta si ya existen).
# Uso:  bash models/012_conteo_12_meses_mdp_previo/TRAER_V5.sh
set -euo pipefail
cd "$(dirname "$0")"
VM=gpu-jupyter-models-ai; Z=us-central1-a; P=ai-models-jupyter; A=sebastian@timbermap.com
G="--zone $Z --project $P --account $A --tunnel-through-iap"
B=/var/www/myflaskapp/model/0_ModelDevelopment/01_MdP_RGB
TAG=mdp_v5_ronda1_20261130
V2B=../008_conteo_12_meses_mdp/02_weights/candidate_v2b_20261105
for f in weights.h5 means.npy stds.npy; do test -e 02_weights/$f && { echo "ABORTO: ya existe 02_weights/$f"; exit 1; }; done
mkdir -p 02_weights

gcloud compute ssh $VM $G --command "set -e; rm -rf ~/bajar_v5; mkdir ~/bajar_v5
sudo cp $B/4_training_model/model_${TAG}_deploy.h5 ~/bajar_v5/weights.h5
sudo cp $B/3_train_array/normdata_meanarray_${TAG}.npy ~/bajar_v5/means.npy
sudo cp $B/3_train_array/normdata_stdarray_${TAG}.npy ~/bajar_v5/stds.npy
sudo chown -R \$(id -u):\$(id -g) ~/bajar_v5; cd ~/bajar_v5; md5sum weights.h5 means.npy stds.npy" | tee 02_weights/MD5_VM.txt
gcloud compute scp $G "$VM:~/bajar_v5/weights.h5" "$VM:~/bajar_v5/means.npy" "$VM:~/bajar_v5/stds.npy" 02_weights/

echo "Verificando md5..."
while read -r h f; do
  l=$(md5 -q "02_weights/$f"); [ "$l" = "$h" ] || { echo "ABORTO: md5 distinto en $f ($l vs $h)"; exit 1; }
  echo "  $f OK $h"
done < 02_weights/MD5_VM.txt
python3 - "$V2B" <<'PY'
import numpy as np, sys
v = sys.argv[1]
for f in ('means.npy', 'stds.npy'):
    a, b = np.load('02_weights/' + f), np.load(v + '/' + f)
    assert a.dtype == b.dtype and np.array_equal(a, b), (f, a, b)
    print('  %s = v2b %s %s' % (f, a, a.dtype))
PY
echo "Listo: 02_weights/ con weights.h5, means.npy, stds.npy (v5). Siguiente: bash CREAR_MODELO.sh"
