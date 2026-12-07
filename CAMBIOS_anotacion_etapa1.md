# Anotación online — Etapa 1 (17/11/2026)

Superadmin puede abrir cualquier job de conteo terminado (de cualquier cuenta), ver la **grilla de tiles que usó el modelo**, y corregir los puntos celda por celda. Todo se guarda en una **ronda** por modelo, para juntar datos de reentrenamiento.
Diseño aprobado: https://claude.ai/artifact/YC76gXenBzTD19xLqSGUq1

**Estado: solo local. No se desplegó nada ni se tocó prod** (ni Cloud SQL, ni GCS, ni Cloud Run).

## Cómo se usa
1. Superadmin → *All jobs* → job de conteo `done` → **✎ Anotar** (también aparece en `/dashboard/jobs` si el job es propio).
   Abre `/dashboard/map?annotate=<job_id>`.
2. Se dibuja la grilla del modelo sobre la imagen de entrada: gris = sin revisar, amarillo = en edición, verde = lista; borde punteado = celda de control.
3. Click en una celda → zoom, se oscurece el resto → **Partir del modelo** (precarga los puntos de producción) o **Empezar de cero** (los del modelo se ven atenuados; `H` los oculta).
4. Herramientas: **Agregar** (A, click), **Mover** (M, arrastrar — también se arrastra en Agregar), **Borrar** (D, click en el punto), **Borrar en recuadro** (B), **Borrar todo en la celda**; deshacer/rehacer `Ctrl/⌘+Z`, `Ctrl/⌘+Shift+Z`.
   Naranja = punto del modelo, azul = agregado. Un punto no puede salir de la celda.
5. **Autosave** 2,5 s después del último cambio; si falla reintenta con backoff (2→4→8…30 s) y muestra un aviso rojo con "Reintentar ahora". Si la celda cambió en otra pestaña → aviso de conflicto con "Recargar la celda". Al cerrar la pestaña con cambios sin guardar el navegador avisa.
6. **Entrenamiento / Control** y **Celda lista ✓** (`Enter`). `Esc` vuelve a la grilla.
7. Panel derecho: conteos de la ronda en curso (en edición, listas train/control, puntos agregados/borrados vs modelo) y lista "Ir a celda" (salta también a celdas de otros jobs).

## Hallazgo: cómo arma la grilla el ml-worker (pedido explícito)
`workers/ml/pipeline.py::run_pipeline`:
1. Baja el **raster original** (`images.gcs_path`, en su CRS nativo — no el COG 3857 del mapa).
2. `geo_utils.resample_to_gsd_if_needed`: **sí remuestrea a 10 cm, pero solo si el GSD real difiere más de 5 %** (una imagen de 10,3 cm se usa tal cual). Corrige el factor de Web Mercator (1/cos lat) en rasters 3857/geográficos; los geográficos además se reproyectan a 3857. Bilinear, mismo origen que la imagen.
3. Si hay AOI: `clip_raster_to_vector` recorta al **bbox del AOI** → el origen de la grilla pasa a ser la esquina sup-izq de ese bbox (no la de la imagen), con la resolución reajustada para que el bbox entre exacto.
4. `tile_processor.run_tile_inference`: tiles de `inference_config.tile_size` (250 px por defecto) desde el píxel (0,0), sin solape. Los tiles fuera del AOI no se infieren. (Conteo V2 / `blob_detection_dual` hace 4 pasadas desplazadas medio tile; la anotación usa la grilla de la pasada 0.)

La API no tiene GDAL, así que `apps/api/annotation_grid.py` **reproduce** esos pasos: lee la cabecera GeoTIFF del original por rangos de GCS (parser TIFF/BigTIFF en Python puro) y aplica la misma aritmética de gdalwarp; las reproyecciones van por PostGIS. **Verificado contra las funciones reales del worker con GDAL**: 12 casos (UTM 8 cm con remuestreo, UTM 10,15 cm sin remuestreo, BigTIFF, PixelIsPoint, Web Mercator, geográfico; con y sin AOI) → mismo tamaño en píxeles, origen con error < 0,01 px, deriva < 0,05 px en el último tile.
Además el worker ahora **guarda la grilla exacta** en `jobs.summary.tile_grid` (jobs nuevos, cuando se despliegue el ml-worker); si existe, la API la usa directo.

## Archivos
Originales en `_backup_anotacion_etapa1/` (mismas rutas relativas).

| Archivo | Cambio |
|---|---|
| `apps/api/annotation.py` (NUEVO) | Router `/annotation`: `GET /job`, `GET /grid`, `GET /cells`, `PUT /cells/{id}`, `POST /cells/{id}/ready`, `GET /rounds`. Migración idempotente de `annotation_rounds` y `annotation_cells` (estilo `database.py`: `CREATE … IF NOT EXISTS` la primera vez, recordado por instancia). Permisos vía `AnnotatorContext`/`can_annotate_job` (hoy solo superadmin; preparado para "anotador global" y "anotador de cuenta"). Hook `on_cell_ready()` con TODO de etapa 2 (recorte). |
| `apps/api/annotation_grid.py` (NUEVO) | Lector de cabecera GeoTIFF + reconstrucción de la grilla del worker (ver arriba). |
| `apps/api/tests/test_annotation_grid.py` (NUEVO) | Compara la grilla reconstruida contra el worker real (necesita GDAL/rasterio, solo local). |
| `apps/api/tests/smoke_annotation_local.py` (NUEVO) | Smoke test de todos los endpoints contra PostGIS local (se niega a correr contra un host que no sea localhost). |
| `apps/api/main.py` | Registra el router; `/jobs/{clerk_id}` devuelve `pipeline_type`. |
| `apps/api/superadmin.py` | **Fix fondo de imagen** (`resolve_job_input_layer`, ver abajo); `/superadmin/jobs` devuelve `pipeline_type`. |
| `workers/ml/pipeline.py` | `summary.tile_grid` con la grilla exacta de la fase 1 (opcional desplegar). |
| `apps/web/src/components/annotation/AnnotationMode.tsx` (NUEVO) | Todo el modo anotación (capas MapLibre, herramientas, atajos, autosave, panel). |
| `apps/web/src/components/annotation/AnnotateButton.tsx` (NUEVO) | Botón "✎ Anotar" (solo superadmin, solo jobs de conteo `done`). |
| `apps/web/src/app/dashboard/map/page.tsx` | Monta `AnnotationMode` con `?annotate=`; al cambiar de mapa base ahora se re-agregan también las capas de resultados (antes desaparecían, incluida la imagen de entrada). |
| `apps/web/src/app/dashboard/jobs/page.tsx` | Botón Anotar en la tarjeta del job. |
| `apps/web/src/app/dashboard/admin/page.tsx` | Botón Anotar en *All jobs*. |
| `deploy_anotacion_etapa1.sh` (NUEVO) | Deploy API + Web (+ ml-worker opcional). **No se corrió.** |

### Tablas
- `annotation_rounds(id, model_id, number, state ∈ en_curso|cerrada|en_entrenamiento|entrenada|archivada, created_at, closed_at, closed_by)` — índice único parcial: una sola `en_curso` por modelo; se crea sola la primera vez que se anota el modelo.
- `annotation_cells(id, round_id, model_id, job_id, image_id TEXT sin FK, image_name, account_id, ix, iy, geom Polygon 4326 (tile completo), purpose train|control, start_mode modelo|cero, status sin_revisar|en_edicion|lista, points jsonb [{lon,lat,src:prod|new}], prod_count, n_added, n_deleted, annotator (clerk id), version, created_at, updated_at)` — `UNIQUE(round_id, job_id, ix, iy)`.
  `n_added` = puntos nuevos; `n_deleted` = puntos del modelo que ya no están (un punto del modelo movido no cuenta como agregado ni borrado).

### Fix: fondo de imagen al abrir el job de otra cuenta
`/superadmin/jobs/{id}/input-layer` armaba la ruta del COG con el clerk_id del **dueño del job** y confiaba en `has_display_cog`; si la imagen vive bajo otro prefijo `users/<id>/` (imagen de un compañero de equipo, imagen re-ingestada/transformada por un worker que escribió con otro clerk_id) o el flag está desfasado, firmaba una URL a un archivo inexistente y el mapa quedaba sin fondo sin ningún error. Ahora: también toma el `image_id` de `input_ref`, prueba prefijos (el de `images.gcs_path`, el dueño de la imagen, el dueño del job) × (`cogs_display`, `cogs`) y firma el primero que **existe**. Además, cambiar de mapa base borraba todas las capas de resultados (incluido el fondo) — corregido en `map/page.tsx`.
⚠️ Sin acceso a prod no pude confirmar cuál de las dos era la causa en el caso real; las dos quedan arregladas.

## Pruebas (todas locales)
- `pytest apps/api/tests/test_annotation_grid.py` → **13/13** (grilla == worker real con GDAL 3.12).
- `smoke_annotation_local.py` contra Postgres 18 + PostGIS 3.7 efímero → **18/18**: 403 a no-superadmin, ronda 1 automática, grilla == worker, detección de remuestreo, recorte al AOI y a AOI ∩ imagen, celda nueva con 3 puntos de prod, PUT + conteos, 409 por versión vieja, lista, `/rounds`, `summary.tile_grid`, job no terminado → 409.
- **E2E en Chrome headless** (componente real + API real + PostGIS local): partir del modelo, agregar, borrar (D), deshacer/rehacer, mover arrastrando, autosave a la DB, borrar en recuadro + deshacer, Control + `Enter` → lista (grilla verde), empezar de cero + `H`, corte de red → aviso rojo → reintento automático → "Guardado ✓", panel de ronda. Encontró y se corrigió un bug (la imagen de fondo quedaba encima de la grilla).
- Web: `tsc --noEmit` sin errores; `next build` OK.
- No probado: login real con Clerk, imágenes/jobs reales de prod, GDAL 3.6 de prod (el worker corre `python:3.11-slim` + gdal-bin de Debian; la aritmética de gdalwarp usada es estable desde hace años, pero conviene validarlo con un job real — ver abajo).

### Cómo probar después del deploy
1. `bash deploy_ingesta_aviso.sh` (pendiente) y después `bash deploy_anotacion_etapa1.sh`.
2. Superadmin → All jobs → un job del modelo 008 terminado → ✎ Anotar. Chequear que la grilla calce con los bordes de tile visibles en el raster de probabilidad (`/superadmin/gcs/signed-url` del `_probabilidad.tif`) o con costuras de detección.
3. Abrir una celda, "Partir del modelo", editar, esperar "Guardado ✓", recargar la página y verificar que los puntos persisten.
4. Para validar la grilla de forma exacta: desplegar el ml-worker (`--con-ml-worker`), correr un job y comparar `summary.tile_grid` con lo que devuelve `/annotation/grid` para un job viejo de la misma imagen+AOI.

## Para decidir (Sebas)
1. **Celdas en el borde del AOI**: hoy se anota el tile completo (es la unidad de entrenamiento), pero los puntos del modelo solo existen dentro del AOI (se ve la línea naranja punteada del recorte). ¿En la etapa 2 se recorta el tile entero (y el anotador completa fuera del AOI) o se enmascara lo de afuera?
2. Editar una celda **lista** la vuelve a "en edición" (hay que marcarla lista de nuevo). ¿OK?
3. Conteo V2 (`blob_detection_dual`): se anota sobre la grilla de la pasada 0. ¿Lo habilitamos o solo `blob_detection`?
4. ¿Desplegar también el ml-worker para que los jobs nuevos guarden la grilla exacta? (Despliega todo el working tree de `workers/ml`.)
5. Cerrar/archivar rondas todavía no tiene endpoint ni UI — queda para la etapa 2.

---

# 1b — Ajustes tras la prueba en prod (17/11/2026, job 92300348…, celda 4,2)
Solo web (`apps/web/src/components/annotation/AnnotationMode.tsx`, `apps/web/src/app/dashboard/map/page.tsx`). Originales en `_backup_anotacion_etapa1b/`. Deploy: `./deploy_anotacion_etapa1b.sh` (no se corrió).

| Problema | Causa | Arreglo |
|---|---|---|
| Puntos casi invisibles, naranjas semitransparentes; grilla débil | **Orden de capas**: `/dashboard/map` carga después las capas propias de la cuenta (`/layers` — en un job propio, la MISMA imagen) y MapLibre las agrega arriba de todo con opacidad 0,85 → tapaban grilla y puntos. Confirmado en el harness (`… > ann-pts > layer-own`). | Las capas de anotación se re-ubican siempre arriba (en cada `idle`, también tras cambiar mapa base). Puntos estilo QGIS: relleno opaco, borde #111, radio fijo 3,5 px (≈7 px), amarillo #FFD633 = modelo, rojo #E53935 = agregado o movido (un punto del modelo movido se detecta comparando con la posición original, sin cambio de API). "Empezar de cero": anillo amarillo hueco. Texto de ayuda actualizado. |
| Grilla poco marcada | Línea 0,6 px gris claro. | Línea blanca 2 px sobre halo oscuro 4 px (celdas editadas en su color de estado), control punteado; celda activa 3 px en su color de estado sobre halo de 6 px. |
| Fondo borroso / puntos no caen sobre copas | Lo que se veía encima era la capa propia de la imagen al 85 % (ver fila 1), y al zoom de celda (barra de 3 m ≈ zoom 22) el COG de 10 cm se sobre-amplía ~3-4× → se ve blando. El COG de display es la imagen a resolución completa (JPEG q82, con overviews), no una versión reducida. | Con el orden arreglado: mapa base < capas de la cuenta < **imagen del job (ann-input)** < grilla < puntos, verificado también después de cambiar el mapa base. Si con esto sigue viéndose borroso, es la resolución propia de la imagen: revisar el GSD de LaCeleste220826S2.tif en Imágenes. |
| Panel: sección Ronda sin números, botones y 4.º recuadro cortados a la derecha | **No lo pude reproducir** con el mismo CSS que prod (mismo hash de chunk) a 1990 y 995 px de ancho; los números sí vienen de la API. Los síntomas son todos "lo de más a la derecha del panel no se ve", es decir contenido más ancho que el panel. | Panel `min(340px, 100%-24px)`, grillas con `minmax(0,1fr)` en estilo inline, filas de botones con `flex-wrap`, números `nowrap`, `overflow-x: hidden`; botón ⟩ para plegar el panel. Además: al abrir una celda el encuadre deja libre el lado del panel (antes parte de la celda quedaba debajo del panel y sus puntos no se podían clickear), y en modo anotación el click ya no abre el panel de propiedades de features del mapa (se superponía a la derecha). |

Pruebas: `tsc` y `next build` OK; harness con el CSS real de producción y el layout real (sidebar 240 + panel de capas) a 1990×1050 y 995×700 en Chrome headless; E2E completo de etapa 1 sigue pasando (agregar, borrar, deshacer/rehacer, mover → rojo, autosave, recuadro, lista, cero + H, error de red + reintento).

---

# 1c — Segunda prueba en prod + sección "Anotación" (17/11/2026)
Originales en `_backup_anotacion_etapa1c/`. Deploy: `./deploy_anotacion_etapa1c.sh` (API → Web; **no se corrió**). Sin cambios en el ml-worker.

## Correcciones
| # | Problema | Causa | Arreglo |
|---|---|---|---|
| 1 | Velo amarillo opaco sobre la celda en edición | El relleno por estado de la grilla (0,32) se dibujaba también sobre la celda activa. | La celda activa no tiene relleno (filtro por `key`), solo el borde de 3 px en su color. En la grilla: sin revisar = solo borde, en edición/descartada 0,12, lista 0,15. |
| 2 | Panel: 5 puntos / 62 modelo, pero en el mapa solo 5 rojos | Con 5 agregados y ningún amarillo, la celda quedó con **0 puntos del modelo**: o se eligió "Empezar de cero" (y los anillos de referencia, que solo existían en ese modo, eran de radio casi igual al punto y podían estar apagados con H), o se usó "Borrar todo" partiendo del modelo (y ahí no había ninguna referencia). No hay acceso a la DB de prod para ver `start_mode` de esa celda. | Anillos amarillos de referencia del modelo en **ambos** modos, visibles por defecto y más grandes que el punto; botón visible "◉ Ver puntos del modelo: Sí/No (H)"; botón **Restaurar puntos del modelo** (agrega los que no están en su posición original; deshacible). |
| 3 | Panel cortado a la derecha (y barra de escala del mapa también) | El contenedor del mapa resulta más ancho que la ventana en el navegador de Sebas. **No se pudo reproducir** con el mismo CSS y layout (sidebar + panel de capas, 2000×1150 y 995×700). | El panel ahora es `position: fixed` (anclado a la ventana, no al mapa) → siempre entra. Además, si el mapa se sale de la ventana, el panel muestra "Aviso técnico: el mapa se sale N px" y deja en la consola del navegador la cadena de contenedores con sus anchos (para encontrar la causa exacta en la próxima prueba). Probado simulando un mapa 408 px más ancho que la ventana: panel y todos los botones visibles. |
| 4 | Ronda sin números | Mismo recorte del #3: los números iban alineados a la derecha, en la zona cortada. | Ahora "Etiqueta: **valor**" alineado a la izquierda; y el panel ya no se corta. |
| 5 | Poder editar una celda sin incluirla | — | Estado nuevo **descartada** (API + migración idempotente del CHECK, compatible con la tabla de etapa 1): `POST /annotation/cells/{id}/discard`; se reabre con `PUT status=en_edicion` (botón "Reabrir"). Conserva los puntos, gris con X en la grilla y tachada en "Ir a celda". **Solo "lista" entra en la ronda**: los totales de puntos agregados/borrados ahora se calculan solo con celdas listas, y la UI lo dice. |
| 6 | Ayuda | — | Desplegable "¿Cómo funciona?" en el panel (estados, Entrenamiento vs Control, colores). |

## Sección "Anotación" (opción 1 de Sebas)
- **Se sacó** el botón Anotar de las tarjetas de `/dashboard/jobs` y de *All jobs* en Superadmin (`AnnotateButton.tsx` eliminado).
- Menú lateral: entrada **Anotación** (`/dashboard/annotation`) visible solo si `GET /annotation/me` → `can_annotate` (hoy superadmin; preparado para anotadores).
- Página: (a) rondas de todos los modelos con estado, barra de progreso y conteos sin revisar/en edición/lista (entr./control)/descartada + puntos agregados/borrados en listas; (b) jobs de conteo terminados de **todas las cuentas** (solo la propia para un futuro anotador de cuenta) con filtros por cuenta, modelo, texto (imagen/email/usuario) y fechas, progreso "listas / celdas" por job y botón **✎ Anotar** → modo anotación. "Salir" del modo anotación vuelve a esta página.
- API nueva: `GET /annotation/me`, `GET /annotation/overview`, `GET /annotation/jobs` (mismos permisos que el resto); tabla `annotation_job_grid` (total de celdas por job, se guarda al abrir la grilla — antes de abrir un job por primera vez el total aparece como "?").

## Pruebas 1c
- Smoke API contra PostGIS local: **29/29** (incluye descartar/reabrir, totales solo de listas, migración desde la tabla de etapa 1 y re-ejecución sin duplicar, `/me`, `/jobs` con filtros y alcance, `/overview`). Grilla vs worker: 13/13.
- Chrome headless 2000×1150 con sidebar + panel de capas: sin velo en la celda activa, anillos por defecto en "cero", toggle y H, restaurar + deshacer, descartar (X) + reabrir, panel y botones dentro de la ventana (también con el mapa forzado 408 px más ancho que la ventana).
- Página Anotación: filtros (texto, modelo), progreso, link Anotar; se corrigió un bucle de recargas si el objeto de usuario cambiaba entre renders.
- `tsc` y `next build` OK.

---

# 1d — Conteo completo del modelo y celdas sugeridas (17/11/2026)
Originales en `_backup_anotacion_etapa1d/`. Deploy: `./deploy_anotacion_etapa1d.sh` (API → Web; **no se corrió**).

1. **Tabla de la sección Anotación**: el botón "✎ Anotar" quedaba cortado porque el contenido (emails / nombres de imagen largos) definía el ancho de las columnas. Ahora `table-layout: fixed` con anchos por columna, Cuenta/Modelo/Imagen con elipsis (+ tooltip), progreso compacto y columna Anotar de 104 px. Verificado a 1440 y 1280 px con sidebar abierto: el botón entra, sin scroll horizontal (queda `overflow-x: auto` como respaldo).
2. **Panel del mapa cortado**: no se tocó (coincide con que también estaba cortado el botón de Chrome → ventana más grande que la pantalla). Se confirmó que el aviso "el mapa se sale N px" aparece si el mapa realmente desborda (simulado con 408 px).
3. **Conteo completo del modelo en la vista general.** "View on map" usa vector tiles (MVT) de `job_vectors.pts_<job>` con tope de 5000 puntos/tile y solo desde z16, transformando cada fila (sin índice). Para anotación hay un endpoint propio `GET /annotation/jobs/{job}/points/{z}/{x}/{y}?clerk_id=` (mismo permiso que el resto): **todos** los puntos desde z16 (tope de seguridad 80k/tile), muestra pareja en z13-15 (la tabla está barajada), y usa el índice espacial (transforma el tile al SRID de los puntos). Estilo tipo QGIS: amarillo, borde oscuro, tamaño según zoom. Botón "Ver conteo del modelo" (activo por defecto); se oculta dentro de una celda abierta (ahí se editan los puntos de esa celda) y vuelve al salir. Además, número de copas del modelo por celda (z ≥ 16,5) y "Total del modelo" en el panel.
   - **Medición local, 372.000 puntos sintéticos** (≈2.240 copas/ha, peor que lo real): grilla + conteo por celda 0,21 s la 1.ª vez y 0,03 s cacheado; tiles 0,01-0,11 s; tile más pesado z16 ≈ 60k puntos / 659 KB; 40 tiles en paralelo 0,53 s sin errores; en Chrome sin GPU la vista carga en ~3 s con ~60k puntos dibujados y se puede desplazar.
   - **Bug encontrado y corregido (aprobado por Sebas para todos los tiles)**: con muchos tiles en paralelo el pool de tiles (5 conexiones) se agotaba y `ThreadedConnectionPool` devolvía **500** en vez de esperar. Afectaba también a "View on map" (`/job-outputs/{id}/tiles`) y a los tiles de vectores. Arreglo en un solo lugar: `database.get_tiles_conn()` ahora toma un semáforo del tamaño del pool y **espera** una conexión libre (hasta 25 s; si no, 503 con `Retry-After`); se libera al cerrar la conexión. En `/job-outputs/{id}/tiles` además se cachea 60 s el chequeo de dueño (output, clerk_id); el resto del endpoint queda idéntico (mismo SQL, mismo tope de 5000/tile, mismo zoom). En anotación se cachean permiso (60 s) y datos del job.
     - Prueba de carga local con el `main.py` real (`apps/api/tests/load_tiles_pool_local.py`), 108 tiles en paralelo (68 de View on map + 40 de anotación), 3 rondas: **código anterior** 35-93 % de 500 en View on map (240 "connection pool exhausted" en el log); **código nuevo** 108/108 OK en las 3 rondas, 0 errores (~1,7 s la ráfaga completa). Respuesta de View on map idéntica byte a byte en 3 tiles; el 403 a otro usuario se mantiene.
     - Archivos: `apps/api/database.py`, `apps/api/main.py` (originales en `_backup_anotacion_etapa1d/`).
4. **Celdas sugeridas.** Conteo por celda calculado una vez por job en PostGIS y guardado en `annotation_job_grid.cell_counts`. Se marca una celda si su densidad (conteo / fracción dentro del AOI) es < 0,6× o > 1,5× la mediana de sus 8 vecinas (mín. 4 vecinas válidas; celdas con < 50 % dentro del AOI no se juzgan), o si está vacía con ≥ 5 vecinas con copas. Constantes en `annotation.py` (`FLAG_*`). En el mapa: borde magenta; en el panel: leyenda "Revisar: conteo raro vs vecinas" y lista "Celdas sugeridas" (top 20, ordenable por rareza / menos / más copas, click abre la celda).

Pruebas 1d: smoke **37/37** (conteo por celda, "alto", "vacía", orden de sugeridas, caché, tiles MVT, 403, zoom bajo); grilla 13/13; Chrome headless: tabla a 1440/1280, vista general con 372k puntos, abrir sugerida, ocultar/mostrar puntos, toggle; regresión completa de 1c OK. `tsc` y `next build` OK.

---

# 1e — Rediseño del panel de anotación (17/11/2026)
Solo web: `apps/web/src/components/annotation/AnnotationMode.tsx`. Original en `_backup_anotacion_etapa1e/`. Deploy: `./deploy_anotacion_etapa1e.sh` (solo web; pide confirmar que 1d ya está desplegada porque usa su API). **No se corrió.** Capturas antes/después en `_capturas_anotacion_1e/`.

- **Alto completo**: el panel va de arriba a abajo de la ventana (12 px de margen), 360 px de ancho, plegable con ⟩. Tres zonas: encabezado fijo (modelo, imagen, Salir) · cuerpo con scroll · **pie fijo con las decisiones** (siempre visible). Antes terminaba 96 px antes del borde y cortaba "Ronda 1…".
- **Celda: pasos 1 Empezar → 2 Corregir → 3 Decidir** arriba de la celda (actual resaltado, hechos con ✓) y etiqueta de estado junto al título (Sin revisar / En edición / Lista · Entrenamiento / Lista · Control / Descartada). El estado de guardado ("Guardado ✓") queda junto al título.
- **"Uso de la celda" se unió a la decisión**: pie con **✓ Lista para entrenamiento** (principal, también `Enter`), **✓ Lista como control** y **Descartar** (secundario). Si la celda ya está lista o descartada, el pie muestra su estado + **Reabrir**, y las herramientas quedan bloqueadas hasta reabrir (antes, editar una celda lista la volvía a "en edición" sin avisar).
- **Herramientas** en una fila de íconos: Agregar A · Mover M · Borrar D · Recuadro B, + Deshacer/Rehacer como íconos. **Más acciones** (más chicas): switch "Ver puntos del modelo (H)", "Restaurar puntos del modelo", "Borrar todo en la celda" (rojo).
- 4 números de la celda (Puntos, Modelo, +Agreg., −Borr.) y una línea de leyenda corta (● modelo · ● agregado/movido · ○ original). El párrafo largo de colores y atajos pasó a **¿Cómo funciona?** (cerrado por defecto).
- **Vista general (sin celda)**: resumen del job con barra apilada por estado, switch "Ver conteo del modelo" + total, leyenda Revisar, **Celdas sugeridas**, resumen de la Ronda; pie con **Abrir siguiente sugerida →**. Con una celda abierta se ocultan esos resúmenes (queda solo "Ronda N: X listas → ver resumen").
- **Después de Lista/Descartar** vuelve a la vista general y el pie muestra el aviso ("Celda 5,12 lista · entrenamiento ✓") arriba del botón "Abrir siguiente sugerida →", que salta las ya decididas.

Pruebas 1e (Chrome headless, layout real con sidebar + panel de capas, 1512×900 y 2000×1150): panel a todo el alto, pie visible, ningún botón cortado (vista general y celda); flujo completo en ambas resoluciones — abrir siguiente sugerida, partir del modelo, agregar, borrar, deshacer/rehacer, mover, switch de referencias, restaurar, Enter → lista/entrenamiento en la DB, aviso + siguiente sugerida distinta, empezar de cero (anillos visibles), lista como control, descartar, reabrir, Esc — 25/25 chequeos por resolución; flujo de 1d (372k puntos, sugeridas, toggle, tabla 1440/1280) OK; aviso de desborde del mapa OK. `tsc` y `next build` OK.
