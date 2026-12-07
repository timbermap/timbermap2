# Anotación online — Etapa 2 (17/11/2026)

Rondas con ciclo de vida, muestra recortada por cada celda lista (con arrays Fase 0 compatibles con el servidor de entrenamiento), métricas modelo vs anotación, visor de ronda y descarga en formato QGIS o npy.
Diseño: https://claude.ai/artifact/YC76gXenBzTD19xLqSGUq1 (Recorte de la muestra · Visor de ronda y análisis · Estados de una ronda · Descargar una ronda).

**Estado: solo local. No se desplegó nada ni se tocó prod.** Originales en `_backup_anotacion_etapa2/`. Captura del visor en `_capturas_anotacion_2/`.

## Orden para ponerlo en producción
1. `./deploy_anotacion_etapa1d.sh` y `./deploy_anotacion_etapa1e.sh` (si no se corrieron).
2. `./CREAR_BUCKET_TRAINING.sh` — crea `gs://timbermap-training` (us-central1, acceso uniforme, versionado; ciclo de vida: versiones viejas 30 días, `tmp/` 7 días) y da `objectAdmin` a las cuentas de servicio **reales** de la API y del raster-worker (las lee de Cloud Run). Idempotente.
3. `./deploy_anotacion_etapa2.sh` — raster-worker → API → web (pregunta antes si 1, 2 están hechos).

Si el bucket no existe todavía, marcar celdas listas funciona igual: la muestra queda en "error" con el mensaje y se reintenta desde el visor ("Reintentar").

## 1. Estados de una ronda (solo superadmin)
`en_curso → cerrada → en_entrenamiento → entrenada`, y `cerrada/entrenada → archivada`.
- **Cerrar**: congela la ronda con sus celdas **listas**; se abre sola la ronda N+1 y las celdas sin revisar / en edición / descartadas pasan a ella con sus puntos. Confirmación dentro de la página (sin `confirm()`), en la tarjeta de la ronda y en el visor.
- **Reabrir**: solo si nunca se entrenó y la ronda en curso que la reemplazó no tiene listas (sus celdas vuelven y esa ronda vacía se borra).
- **Archivar**: rondas cerradas o entrenadas.
- **Entrenamientos** (`round_trainings`, manual — el entrenamiento sigue en la VM): "Marcar en entrenamiento" (nota, versión de pesos) y luego "Marcar entrenada" (resultado, versión, publicada sí/no).

## 2. Muestra al marcar una celda lista
API (`annotation_round.handle_cell_ready`, llamado desde el "lista") → métricas + fila en `annotation_samples` → Cloud Task a raster-worker `POST /annotation/sample` (cola `raster-ingest`).
El worker (`workers/raster/annotation_samples.py`) lee la ventana de la celda del raster **original** (directo desde GCS con `/vsigs/`) y la lleva a la grilla del modelo (mismo CRS, origen y resolución que el ml-worker; bilinear) y escribe en `gs://timbermap-training/<modelo>/ronda_<n>/<job8>_<ix>_<iy>_v<k>/`:
`cell.tif` (250×250) · `mask.tif` (1 = dentro del AOI) · `thumb.png` · `points.geojson` · `meta.json` · `input/output/valid_array_3bands_v<k>.npy`.

**Fase 0**: réplica de `00_AI_Timbermap/_prueba_01_MdP_RGB/fase0_local.py` (perfil 01_MdP_RGB: 250 px, discos radio 5/4/3, npy v1.0 sin pickle). El raster-worker no tiene OpenCV: los píxeles de `cv2.circle` para radios 0–6 están precalculados (OpenCV 4.13) como constantes — mismo resultado píxel a píxel. **Verificado: arrays idénticos a `fase0_local.py` original** (imagen y máscara, clases 0–3).

## 3. Métricas y visor
- Al marcar lista se guarda `annotation_cells.metrics`: emparejamiento uno a uno ≤ `MATCH_DIST_M` (1,0 m desde la 2c; antes 1,5 m) (greedy por distancia), solo dentro del AOI → precisión (de las copas del modelo, cuántas confirmó el anotador), recall (de las anotadas, cuántas tenía el modelo), F1, diferencia de conteo %, duplicados < 0,5 m, alertas.
- Alertas: lista con 0 puntos · duplicados < 0,5 m · conteo > 30 % distinto del modelo · densidad atípica vs las celdas listas vecinas (< 0,6× o > 1,5× la mediana, ≥ 3 vecinas).
- Visor `/dashboard/annotation/round/<id>`: estado y acciones, entrenamientos, descarga, métricas de la ronda (micro-promedio; también entrenamiento vs control), tabla por imagen, cobertura (aviso si control < 10 %), alertas con link a la celda, miniaturas con los puntos (anillo amarillo = modelo, rojo = agregado, naranja = punto del modelo conservado), filtros por imagen, anotador, uso, inicio y "solo con alertas".

## 4. Descargar ronda
Solo rondas cerradas o posteriores. `POST /annotation/rounds/<id>/download?format=qgis|npy` encola el armado en el raster-worker (`POST /annotation/export`); el zip va a `tmp/exports/…zip` (se borra a los 7 días) y el visor muestra el link firmado (7 días).
- **QGIS / subida** (misma estructura que `armar_subida.py` / `fase0_local.py`): `0_traindata/<Id>_<imagen>.tif` (recorte a la grilla del modelo de las celdas listas + 8 px), `1_trainshapes/modelo_grid_extent_full.csv` (`id,ImageId`), `modelo_fishnet_grid_extent.csv` en el **orden del Fase 0 V2 del servidor** (`id,left,top,right,bottom,image,train` — el notebook `_servidor/0_MdP_plantacion_Fase0_array_generator_V2.ipynb` la lee por posición con `names=['id','MINX','MAXY','MAXX','MINY','image','train']`; **train 1 = entrenamiento, 2 = control, 0 = resto**) + `modelo_fishnet_grid_extent_local.csv`, la misma grilla en el orden local (`…,train,image`) que leen `fase0_local.py` / `armar_subida.py`, `modelo_xy_deadtree.csv` (`X,Y,id,clase`, clase 0), `LEEME.txt`.
- **npy**: `3_train_array/input|output|valid_array_3bands_v<Id>.npy` (celdas train=1) y `…_control_v<Id>.npy` (train=2), + los CSV.
- Celdas de una misma imagen a más de 4 tiles se recortan como zonas separadas (`_z1`, `_z2`…) para no generar recortes enormes.
- **Verificado: correr el `fase0_local.py` original sobre el zip QGIS da exactamente los arrays del zip npy.**

## Archivos
| Archivo | Cambio |
|---|---|
| `apps/api/annotation_round.py` (NUEVO) | Acciones de ronda, entrenamientos, detalle del visor, muestras (gancho de "lista", reintento), descargas; `/annotation/_store/…` solo en pruebas locales. |
| `apps/api/annotation_metrics.py` (NUEVO) | P/R/F1 a `MATCH_DIST_M` (1,0 m desde la 2c), duplicados, alertas, densidad atípica (puro Python). |
| `apps/api/training_store.py` (NUEVO) | Bucket de entrenamiento (GCS) o carpeta local para pruebas; URLs firmadas. |
| `apps/api/annotation.py` | Tablas `round_trainings`, `annotation_samples`, `annotation_exports`, columna `annotation_cells.metrics` (idempotente); `on_cell_ready` llama al gancho. |
| `apps/api/tasks.py` | `enqueue_annotation_task` (Cloud Tasks → raster-worker). |
| `apps/api/main.py` | Registra el router nuevo. |
| `workers/raster/annotation_samples.py` (NUEVO) | Recorte, Fase 0, máscara de AOI, miniatura, exportes, estado en la DB. |
| `workers/raster/main.py` | `POST /annotation/sample`, `POST /annotation/export` (síncronos, como `/transform`). |
| `apps/web/src/app/dashboard/annotation/round/[id]/page.tsx` (NUEVO) | Visor de ronda. |
| `apps/web/src/app/dashboard/annotation/page.tsx` | Tarjeta de ronda: Ver ronda · Cerrar ronda (confirmación en la página) · Descargar ronda. |
| `CREAR_BUCKET_TRAINING.sh`, `deploy_anotacion_etapa2.sh` (NUEVOS) | No se corrieron. |
| Tests: `apps/api/tests/smoke_annotation_local.py`, `workers/raster/tests/test_annotation_samples.py` | Ver abajo. |

## Pruebas (todas locales)
- Smoke API contra PostGIS local (UTF-8) con el handler **real** del raster-worker en proceso y carpeta local como bucket: **58/58** (incluye ciclo cerrar → reabrir → entrenar → entrenada → archivar, muestra ok con sus 8 archivos, `cell.tif` alineado exacto a la celda, métricas, descargas QGIS y npy, y `fase0_local.py` original sobre el zip QGIS == zip npy).
- Raster-worker: **4/4** (plantillas == `cv2.circle`; Fase 0 == `fase0_local.py`; muestra completa; con grilla coincidente `cell.tif` == ventana del original píxel a píxel).
- Grilla vs ml-worker: 13/13. Web: `tsc` y `next build` OK.
- Visor en Chrome headless con 8 celdas reales recortadas: 11/11 (miniaturas, puntos, métricas, alertas, filtros, cerrar con confirmación, estados siguientes).
- Bug encontrado y corregido: la alerta "lista con 0 puntos" saltaba en celdas cuyos puntos caían fuera del AOI.

## Para decidir (Sebas)
1. ~~**Fuera del AOI**~~ **Resuelto (Sebas, 18/11) → (b)**: celdas con < 50 % dentro del AOI fuera de la descarga; ver 2c. Original: las muestras marcan esas zonas en `valid_array`/`mask.tif` (no como "sin copas"), pero el **Fase 1 actual no usa `valid_array`**: si se entrena tal cual, una celda de borde enseña "sin copas" fuera del AOI. Opciones: (a) que Fase 1 use la máscara, (b) excluir celdas con `aoi_fraction` < X, (c) aceptarlo.
2. **Corrimiento de 1 px del Fase 0**: el `fase0_local.py` (y por lo tanto el npy, réplica exacta) recorta la celda corrida 1 fila por el redondeo de `get_scalers` (`w·w/(w+1)` + `ceil`). Imagen y máscara se corren juntas (el par está bien alineado). Se dejó igual por compatibilidad; avisar si se prefiere el recorte exacto.
3. ~~Orden de columnas de la grilla~~ **Resuelto (Sebas, 18/11)**: `modelo_fishnet_grid_extent.csv` va en el orden del servidor (`…,image,train`) y se agrega `modelo_fishnet_grid_extent_local.csv` en el orden local para `fase0_local.py` (explicado en `LEEME.txt`). `modelo_grid_extent_full.csv` (`Id,ImageId`, por posición) y `modelo_xy_deadtree.csv` (`X,Y,id,clase`, por nombre) ya coincidían con lo que lee el servidor. Prueba: el `fase0_local.py` original corrido con la `_local` da los mismos arrays que el zip npy; las dos grillas tienen las mismas celdas. Smoke **61/61**. Versión anterior en `_backup_anotacion_etapa2/punto2_orden_columnas/`.
4. **P/R/F1**: distancia fijada en **1,0 m** (Sebas, 18/11; ver 2c). Original: no encontré el código de la evaluación "v3" en `00_AI_Timbermap`; se usó emparejamiento uno a uno ≤ 1,5 m greedy por distancia. Confirmar que es el mismo criterio.
5. **Control en el npy**: las celdas de control van en archivos aparte (`…_control_v<Id>.npy`), nunca mezcladas con las de entrenamiento.

---

## Copas en el borde de la celda (banda de 1 m) — 18/11/2026
Versión anterior en `_backup_anotacion_etapa2/punto_borde/`. Deploy: si `deploy_anotacion_etapa2.sh` **todavía no se corrió**, alcanza con ese (ya incluye esto); si **ya se corrió**, `./deploy_anotacion_etapa2b.sh` (API + web; el raster-worker no cambió).

**Cómo lo hace el flujo QGIS/VM**: el Fase 0 V2 del servidor (`mask_for_polygons`) dibuja con `cv2.circle` los discos de **todos** los puntos de la imagen sobre una máscara del tamaño de la imagen y recién después recorta las celdas; `fase0_local.py` hace lo mismo (dibuja los puntos hasta un radio fuera de la ventana). O sea: una copa centrada justo afuera de una celda de entrenamiento aporta la parte de su disco que cae adentro — siempre que esté digitalizada.

**Qué cambió**
1. **Editor**: se aceptan copas hasta **1 m** fuera de la celda (radio máx. del disco del Fase 0 = 5 px ≈ 0,5 m a 10 cm, + margen; constante `BAND_M`), con la banda dibujada como un contorno punteado tenue. Más lejos, se rechaza con aviso. El encuadre deja la banda visible (antes el borde derecho podía quedar debajo del panel).
2. **Vecinas**: al abrir una celda se ven, en gris y de solo lectura, las copas guardadas en las 8 celdas vecinas que caen en su banda o adentro (`neighbor_points`), para no marcar dos veces la misma copa del borde.
3. **Muestra y descarga**: incluyen las copas de la banda; la muestra de una celda incluye además las copas de las vecinas cerca del borde (como hace el Fase 0 con todos los puntos de la imagen). Una misma copa marcada en la banda de una celda y adentro de la vecina sale **una sola vez** (< 0,5 m entre celdas distintas → queda la interior).
4. **Métricas**: P/R/F1 cuentan solo copas **de adentro** (del modelo y anotadas), pero el emparejamiento puede cruzar el borde (copa del modelo adentro ↔ copa anotada en la banda = acierto). Se guardan `tp_prod` y `tp_ann` por separado; el visor los usa.

**Pruebas**: smoke **66/66** (vecinas visibles, métricas de A con 1 adentro + 1 en la banda, muestra de B sin duplicar la copa del borde, export con la copa una sola vez, `fase0_local.py` original sobre el zip QGIS == zip npy); métricas 3/3 (acierto a través del borde, la banda no penaliza, dedupe); raster-worker 5/5 (una copa 0,3 m afuera mete parte de su disco en la celda; a 1 m ya no llega); navegador: banda dibujada, vecina visible, click a 0,5 m afuera aceptado, a 2 m rechazado. `tsc` y `next build` OK.

---

## 2c — Descarga sin celdas de borde + emparejamiento a 1,0 m — 18/11/2026
Decisiones de Sebas sobre los puntos 1 y 4 de "Para decidir". Originales en `_archivo/_backup_anotacion_etapa2c/`. Deploy: `./deploy_anotacion_etapa2c.sh` (API + web; **el raster-worker no cambió**, el filtro va en la API). **No se corrió; nada en prod.**

**1. Celdas con < 50 % dentro del AOI fuera de la descarga** (constante `MIN_AOI_FRACTION_EXPORT = 0.5` en `annotation_metrics.py`)
- `POST /annotation/rounds/<id>/download` calcula la fracción de cada celda lista (área del tile completo ∩ AOI / área del tile, en PostGIS; sin AOI = 1) y **no manda** al raster-worker las de < 50 %: no aparecen como train/control en ninguno de los dos zips (QGIS y npy) ni salen sus copas. Las copas de una celda excluida que caen a ≤ 1 m (`BAND_M`) de una celda incluida vecina se pasan a esa, para que su disco siga entrando en el borde (como el Fase 0, que usa todos los puntos de la imagen). Si todas las listas quedan excluidas → 409 con el motivo. La respuesta trae `excluded`.
- Las celdas siguen existiendo y se anotan igual (editor sin cambios).
- `GET /rounds/<id>/detail`: cada celda trae `aoi_fraction` e `in_export`; la ronda trae `export_excluded`. Visor: aviso en "Descargar ronda" (N de M se descargan), en Cobertura ("N excluidas de la descarga") y en la tarjeta de la celda: "no entra en la descarga (<50% dentro del AOI)".
- El `LEEME.txt` del zip no menciona las excluidas (para eso habría que tocar el raster-worker; avisar si se quiere).

**2. Distancia de emparejamiento única: `MATCH_DIST_M = 1.0`** (antes 1,5 m; `MATCH_M` queda como alias)
- Una sola constante en `annotation_metrics.py`; la usan las métricas de cada celda y el visor la lee de la API (`match_dist_m` → "emparejamiento a 1 m"). Para cambiarla: editar esa línea y desplegar la API.
- **Métricas ya guardadas con 1,5 m**: cada celda guarda `metrics.match_m`; al abrir el detalle de la ronda se recalculan (y guardan) las listas cuyo `match_m` ≠ `MATCH_DIST_M`. Idempotente: la segunda vez no recalcula nada (`metrics_recomputed` = 0). Las rondas que nadie abre quedan con lo viejo hasta que se abran. El `meta.json` de las muestras ya recortadas conserva la copia de las métricas de cuando se recortó.

**Pruebas (locales; PostGIS efímero)**: smoke **74/74** (las 66 de antes + celda de borde con ~30 % dentro del AOI: visor la marca fuera de la descarga, ausente de los zips QGIS y npy — ni train/control en la grilla ni su copa —, el npy tiene exactamente las celdas train incluidas; visor recibe 1,0 m y 0,5; métricas puestas a 1,5 m se recalculan con 1,0 y se guardan; segunda apertura no recalcula; `fase0_local.py` original sobre el zip QGIS == zip npy). Métricas 5/5 (a 0,9 m empareja, a 1,2 m ya no; `metrics_stale`). Raster-worker 5/5. `tsc` y `next build` OK.
