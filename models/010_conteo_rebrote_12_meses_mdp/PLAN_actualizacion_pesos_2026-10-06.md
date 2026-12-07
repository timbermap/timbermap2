# Actualización de pesos — 010 Conteo Rebrote 12 Meses MdP

Objetivo: reemplazar en producción los pesos del 15-sep-2026 por los reentrenados en el servidor el 06-oct-2026.
`model_id` = `29b299bd-ca53-4f01-87cc-20946b5cbf17`. Estado: **plan, nada ejecutado.**

## Estado actual (verificado 2026-11-04, solo lectura)

| GCS (`gs://timbermap-data/models/29b2…/`) | Tamaño | Fecha | md5 (base64) | = local `02_weights/` |
|---|---|---|---|---|
| `weights.h5` | 23 704 256 | 2026-09-15 | `41+hCxNtf6jwLbAf70mKTA==` | `model_mdp_rebrote.h5` ✅ |
| `means.npy` | 134 | 2026-09-15 | `FBHLdb3GRg09R3Dsftj1Ew==` | `normdata_meanarray_mdp_rebrote.npy` ✅ |
| `stds.npy` | 134 | 2026-09-15 | `eM8KjE2jZYTxPi6myRTqoQ==` | `normdata_stdarray_mdp_rebrote.npy` ✅ |

Además están `sample_image_large.jpg` y `sample_image_small.jpg`, que no se tocan. El bucket **no tiene versionado**, así que el respaldo del paso (b) es obligatorio.

Servidor (versión nueva, 06-oct-2026), en `/var/www/myflaskapp/model/0_ModelDevelopment/01_MdP_RGB/`:
- `4_training_model/model_mdp_rebrote.h5`: md5 hex `ca88d96eb519588e5c9112cb2518e5fd`
- `3_train_array/normdata_meanarray_mdp_rebrote.npy`: md5 hex `ba2624fd3314df23f7eca6f216cf2d7c`
- `3_train_array/normdata_stdarray_mdp_rebrote.npy`: md5 hex `3d0d78bf18528f4760288929006de539`

Los `.npy` están en `3_train_array/`, no en `4_training_model/`.

## Cómo funciona la carga en producción (por qué el plan es así)

- `workers/ml/model_loader.py` lee las filas de `model_artifacts` (`artifact_key` → `gcs_path`) y descarga esos paths. Se usan los nombres fijos `weights.h5`, `means.npy` y `stds.npy`. **No sirve `sync_weights.sh push`**: hace rsync por nombre de archivo local y dejaría objetos `model_mdp_rebrote.h5` y otros al lado, sin que nadie los lea.
- La caché `_cache` está en memoria y su clave es **solo `model_id`**. Cambiar el nombre o la ruta del archivo **no** la invalida: un worker caliente sigue usando los pesos viejos. `clear_cache()` existe, pero nadie la llama. La única forma de invalidarla es arrancar un contenedor nuevo, es decir, una revisión nueva de `timbermap-ml-worker`. El servicio tiene `min-instances 0` y `max-instances 1`, así que también se limpia sola cuando escala a cero, pero no conviene depender de eso.
- Subir sobre los **mismos** `gcs_path` deja válidas las filas de `model_artifacts`. El "confirm" de superadmin solo actualiza `file_size_bytes` y `uploaded_at` (para auditoría), y es opcional.

## Pasos

### (0) Antes de subir — Claude
Comparar los notebooks nuevos (`2_…_prediction_Plantacion_MDP-Rebrote.ipynb` y `3_MdP_Plantacion_Fase3_rastertopoint.ipynb`, ambos del 06-oct) contra `workers/ml/runners/blob_detection.py` y la config del modelo: tile size, threshold, distancia mínima y orden de bandas. Si cambió algo, se avisa antes de subir.

### (a) Descargar del servidor — **Sebas** (IAP, con su cuenta)
```bash
gcloud compute scp --tunnel-through-iap --account sebastian@timbermap.com --project ai-models-jupyter --zone us-central1-a --ssh-key-file ~/.ssh/oldtimbermap "sebastian@gpu-jupyter-models-ai:/var/www/myflaskapp/model/0_ModelDevelopment/01_MdP_RGB/4_training_model/model_mdp_rebrote.h5" "sebastian@gpu-jupyter-models-ai:/var/www/myflaskapp/model/0_ModelDevelopment/01_MdP_RGB/3_train_array/normdata_meanarray_mdp_rebrote.npy" "sebastian@gpu-jupyter-models-ai:/var/www/myflaskapp/model/0_ModelDevelopment/01_MdP_RGB/3_train_array/normdata_stdarray_mdp_rebrote.npy" "sebastian@gpu-jupyter-models-ai:/var/www/myflaskapp/model/0_ModelDevelopment/01_MdP_RGB/2_MdP_plantacion_Fase2_prediction_Plantacion_MDP-Rebrote.ipynb" "sebastian@gpu-jupyter-models-ai:/var/www/myflaskapp/model/0_ModelDevelopment/01_MdP_RGB/3_MdP_Plantacion_Fase3_rastertopoint.ipynb" ~/Documents/10_new_timbermap/models/010_conteo_rebrote_12_meses_mdp/_incoming_2026-10-06/
```
Después, **Claude** verifica los md5 contra los de arriba y deja `02_weights/` así:
- Los archivos actuales pasan a `*_2026-09-15.bak`: `model_mdp_rebrote_2026-09-15.bak.h5`, `normdata_meanarray_mdp_rebrote_2026-09-15.bak.npy` y `normdata_stdarray_mdp_rebrote_2026-09-15.bak.npy`.
- Los nuevos se mueven desde `_incoming_2026-10-06/` con su nombre original.
- Los notebooks van a `01_notebooks_raw/`.

### (b) Respaldo en GCS de lo que está en producción — **Sebas**
La cuenta `claude@` es de solo lectura.
```bash
gcloud storage cp --account sebastian@timbermap.com gs://timbermap-data/models/29b299bd-ca53-4f01-87cc-20946b5cbf17/weights.h5 gs://timbermap-data/models/29b299bd-ca53-4f01-87cc-20946b5cbf17/means.npy gs://timbermap-data/models/29b299bd-ca53-4f01-87cc-20946b5cbf17/stds.npy gs://timbermap-data/models/29b299bd-ca53-4f01-87cc-20946b5cbf17/backup_2026-09-15/
```

### (c) Subida, sobre los mismos nombres que usa producción — **Sebas**
```bash
cd ~/Documents/10_new_timbermap/models/010_conteo_rebrote_12_meses_mdp/02_weights
```
```bash
gcloud storage cp --account sebastian@timbermap.com model_mdp_rebrote.h5 gs://timbermap-data/models/29b299bd-ca53-4f01-87cc-20946b5cbf17/weights.h5
```
```bash
gcloud storage cp --account sebastian@timbermap.com normdata_meanarray_mdp_rebrote.npy gs://timbermap-data/models/29b299bd-ca53-4f01-87cc-20946b5cbf17/means.npy
```
```bash
gcloud storage cp --account sebastian@timbermap.com normdata_stdarray_mdp_rebrote.npy gs://timbermap-data/models/29b299bd-ca53-4f01-87cc-20946b5cbf17/stds.npy
```
Hay que subir los tres juntos. Si se sube el `.h5` sin sus `.npy`, la normalización queda mal y el modelo falla sin dar error.
Después, **Claude** verifica los md5 en GCS (solo lectura) contra los del servidor.

### (d) Registro de artifacts — opcional
Los `gcs_path` no cambian, así que las filas siguen siendo válidas. Para que `uploaded_at` y `file_size_bytes` reflejen la subida, usar Superadmin → Modelos → 010 → Artefactos y volver a subir cada uno (claves `weights`, `means` y `stds`). La UI hace upload-url, PUT y confirm. Si se hace por la UI, se puede saltar el paso (c), porque la UI sube a los mismos paths.

### (e) Invalidar la caché del ml-worker
1. **Claude** (solo lectura) comprueba que no haya jobs en curso:
   ```bash
   gcloud tasks list --queue ml-inference --location us-central1 --project timbermap-prod
   ```
   Además revisa los logs recientes de `timbermap-ml-worker`. También se puede mirar `/dashboard/admin`, en jobs `running`.
2. **Sebas** fuerza una revisión nueva (sin rebuild):
   ```bash
   gcloud run services update timbermap-ml-worker --account sebastian@timbermap.com --project timbermap-prod --region us-central1 --update-labels=refresh=$(date +%s)
   ```
   La revisión actual es `timbermap-ml-worker-00083-mss`; la nueva debe ser la 00084.

### (f) Verificación con un job de prueba — **Sebas** en la app, **Claude** revisa
1. Lanzar 010 sobre una imagen RGB de rebrote MdP a unos 10 cm de GSD, idealmente la misma que se usó con la versión anterior, para comparar.
2. **Claude** revisa en los logs de la revisión nueva que aparezcan `Loading artifacts for model 29b299bd…` y `Downloaded models/29b2…/weights.h5` (no `Using cached artifacts`), y que `means`/`stds` muestren shape (3,).
3. Comparar el conteo y el mapa contra el job anterior. Si sale peor, rollback: copiar `backup_2026-09-15/*` de vuelta a los mismos paths y repetir (e).
