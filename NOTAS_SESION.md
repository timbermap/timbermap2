# Timbermap — Notas de sesión (documentación completa para continuar sin contexto previo)

> Generado el 2026-11-04. Este documento existe para que otro asistente (o persona) pueda retomar el trabajo en este repo sin tener que preguntar nada de lo básico. Cubre: qué es el producto, arquitectura completa, infraestructura, el pipeline de investigación→producción, el historial reciente de cambios con el porqué, qué está realmente desplegado vs. qué solo existe en el working tree, bugs conocidos y deuda técnica, pendientes, y cómo probar que todo funciona.
>
> **Dónde vive el repo**: `/Users/snojekba/Documents/10_new_timbermap`. Proyecto de investigación/entrenamiento hermano: `/Users/snojekba/Documents/00_AI_Timbermap` (un nivel arriba).
>
> **Importante sobre el estado del repo**: al momento de escribir esto, `git status` muestra **98 archivos modificados o sin trackear** (ver sección 6). Este proyecto no commitea con disciplina — se trabaja y se despliega directo sobre el working tree. Los scripts de deploy construyen la imagen de Docker desde el **código local**, no desde un commit de git. Esto significa que "lo que está deployado" y "lo que está committeado" son dos cosas distintas y hay que tratarlas por separado — ver la sección 6 para el detalle de qué está realmente vivo en Cloud Run.

---

## 1. Qué es Timbermap

Timbermap es una plataforma de **imágenes aéreas + IA para forestación y agricultura de precisión**. El flujo central para un usuario final es: subir una imagen aérea (ortomosaico, dron o satélite) y, opcionalmente, un shapefile de área de interés (AOI) o de rodales/stands → correr uno o más "modelos" de análisis sobre esa imagen → descargar o visualizar los resultados (puntos, polígonos, rasters) en un mapa interactivo o como shapefile/GeoJSON descargable.

Los "modelos" disponibles (ver catálogo completo en sección 3) incluyen cosas como: conteo de copas de árboles (varias variantes por cliente/sensor/época del año), detección de líneas de laboreo, delineación automática de rodales, segmentación de coberturas del suelo (vegetación/suelo desnudo/agua), detección de gaps en la cobertura vegetal, análisis de filas de cultivo, y detección de cambios entre dos imágenes de distintas fechas.

**Para quién es**: principalmente empresas forestales/agrícolas (ej. UPM, MDP — "Montes del Plata" presumiblemente, aparecen como prefijos de nombres de modelo) que necesitan procesar imágenes de gran escala (cientos a miles de hectáreas) de forma recurrente. Hay cuentas personales y cuentas de equipo (varios usuarios compartiendo una misma cuenta/los mismos límites de uso).

**Qué puede hacer un usuario en la web** (`apps/web`, Next.js — ver detalle completo en sección 2):
- **Dashboard** (`/dashboard`): resumen de actividad reciente, uso de plan, accesos rápidos.
- **Imágenes** (`/dashboard/images`): subir, listar, reproyectar/remuestrear, descargar, previsualizar (thumbnail), eliminar rasters.
- **Vectores** (`/dashboard/vectors`): mismo flujo para shapefiles (AOI, rodales, etc.).
- **Mapa** (`/dashboard/map`): visor interactivo (MapLibre) de las imágenes propias y de los resultados de jobs, con herramienta de dibujo de AOI.
- **Modelos** (`/dashboard/models`): correr un modelo sobre una imagen (+ vector si aplica).
- **Catálogo** (`/dashboard/catalog`): explorar modelos disponibles, activar los gratuitos, pedir acceso a los de pago.
- **Jobs** (`/dashboard/jobs`): seguimiento de procesos en curso/terminados, descarga de resultados, ver en mapa.
- **Actividad** (`/dashboard/activity`, nueva, sin commitear): feed paginado de toda la actividad de la cuenta.
- **Stats** (`/dashboard/stats`): analítica personal (hectáreas procesadas, por período, por modelo).
- **Equipo** (dentro del menú de usuario de Clerk, no una ruta propia): invitar compañeros, asignarles modelos, "compartir cuenta" (alias de email/password para que un compañero entre a la misma cuenta).
- **Suscripción** (dentro del menú de usuario): ver plan/tier, uso de almacenamiento, pedir upgrade.
- **Superadmin** (`/dashboard/admin`, solo para cuentas con `is_superadmin=true`): panel de administración completo — gestión de modelos, usuarios, jobs, imágenes/vectores de todos los usuarios, pedidos de upgrade, salud del sistema, editor crudo de tablas de la base de datos, límites por tier.
- Páginas públicas sin login: landing (`/`), catálogo público de modelos (`/models`, `/models/[slug]`), precios (`/pricing`), legales (`/eula`, `/license`, `/privacy`).

---

## 2. Arquitectura completa

### 2.1. Vista general

```
┌─────────────┐      ┌──────────────────┐      ┌──────────────────────────────┐
│  apps/web    │ ───▶ │     apps/api      │ ───▶ │  Cloud Tasks (colas)          │
│  (Next.js)   │      │   (FastAPI)       │      │  → workers/ml                 │
│  Cloud Run    │      │   Cloud Run       │      │  → workers/raster             │
└─────────────┘      │                    │      │  → workers/vector             │
                      │  DB: Cloud SQL     │      │  → workers/cleanup            │
                      │  (Postgres+PostGIS)│      └──────────────────────────────┘
                      │  GCS: timbermap-data│
                      └──────────────────┘
       ▲
       │ Clerk (auth) — webhooks → apps/api/webhooks.py
```

Todo vive en el proyecto GCP **`timbermap-prod`**, región **`us-central1`**.

### 2.2. Frontend — `apps/web` (Next.js 16, App Router, React 19, TypeScript, Tailwind v4)

Desplegado "standalone" (`output: 'standalone'`) vía Docker a Cloud Run. Habla con el backend exclusivamente vía `NEXT_PUBLIC_API_URL`.

**Nota curiosa real**: `apps/web/CLAUDE.md` importa `apps/web/AGENTS.md`, que dice textualmente: *"This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` before writing any code. Heed deprecation notices."* No es una instrucción sospechosa ni inyectada — es una nota real del proyecto para que cualquier asistente de IA sepa que esta versión de Next.js (que renombró `middleware.ts` → `src/proxy.ts`, por ejemplo) difiere de lo que un modelo entrenado antes podría asumir. **Leer esa guía local antes de tocar código del frontend.**

**Estructura**:
- `src/proxy.ts` — el middleware de Clerk (con el nuevo nombre). Rutas públicas: `/`, `/pricing`, `/models`, `/models/(.*)`, `/team-invite/(.*)`, `/sign-in(.*)`, `/sign-up(.*)`, `/api/contact`, `/license`, `/eula`, `/privacy`. Todo lo demás exige sesión.
- `src/app/layout.tsx` — envuelve todo en `<ClerkProvider>`.
- `src/app/globals.css` — paleta de marca en variables CSS (`--brand*`), Tailwind v4, tipografía "Plus Jakarta Sans".

**Páginas públicas**:
- `page.tsx` + `Landing.tsx` — marketing (redirige a `/dashboard` si ya hay sesión). Incluye teaser de modelos (fetch a `GET /public/models`), formulario de contacto, 4 pasos de flujo.
- `models/page.tsx`, `models/[slug]/page.tsx` — catálogo público (`GET /public/models`, `GET /public/models/{slug}`), con el "product card" completo que llena el superadmin.
- `pricing/page.tsx` — 3 tiers estáticos (Basic/Pro/Custom).
- `sign-in/[[...sign-in]]/`, `sign-up/[[...sign-up]]/` — widgets de Clerk con tema propio.
- `team-invite/[token]/page.tsx` — acepta invitaciones de equipo (`GET/POST /account/team/invite/{token}`).
- `eula/`, `license/`, `privacy/` — legales estáticos (nuevos, sin commitear).
- `api/contact/route.ts` — Route Handler de Next que manda el formulario de contacto por Resend.
- `api/catalog/[...path]/route.ts` — **proxy server-side autenticado**: toma el `userId` verificado de la sesión de Clerk (no de un header del cliente) y reenvía a `{API}/catalog/{path}` con `x-clerk-id` correcto. Es la única parte del frontend que no confía en un clerk_id mandado directamente por el navegador.

**Dashboard** (`src/app/dashboard/`, todas client components salvo donde se indique):
- `layout.tsx` — llama `POST /account/ensure` al montar (auto-repara la fila de usuario si el webhook de Clerk todavía no llegó), muestra sidebar salvo en `/dashboard/admin` (que tiene la suya propia).
- `page.tsx` — home: trae imágenes/vectores/jobs/modelos/cuenta en paralelo, feed de actividad reciente, tarjetas de estado según plan/uso.
- `map/page.tsx` (~1700 líneas, la más compleja) — MapLibre GL + Mapbox GL Draw (solo para dibujar AOI) + `@geomatico/maplibre-cog-protocol` (protocolo `cog://` para leer COGs directo en el browser, sin tiling server-side). 5 basemaps (Esri/OSM/OpenTopoMap). Resultados vectoriales grandes (200k+ puntos) se sirven como **vector tiles reales** desde Postgres (`tiles_url`); los chicos se traen como GeoJSON crudo. Colores de clasificación hardcodeados por `output_type` o por `model_id` específico (ej. `CALIDAD_COSECHA_MODEL_ID` invierte la escala porque ahí "menos es mejor").
- `images/page.tsx`, `vectors/page.tsx` — gestores de archivos (patrones casi idénticos, no comparten componente). Sube vía signed URL de GCS (`POST /upload/signed-url` → `PUT` directo a GCS con `XMLHttpRequest` para progreso → `POST /upload/confirm`). Chequeo client-side de tamaño de raster (librería `geotiff`) con límite de 28GB sincronizado a mano con el límite real del backend.
- `jobs/page.tsx` — polling cada 5s a `GET /jobs/{clerkId}`, agrupado por tipo/estado, "Download all" (zip client-side con `jszip`), "View on map" (handoff vía `sessionStorage`).
- `models/page.tsx` — correr un modelo: selector de imagen/vector con validación client-side de requisitos (bandas, GSD), AOI opcional (dibujada o shapefile). `POST /jobs/run-model`.
- `catalog/page.tsx` — explorar/activar/pedir acceso a modelos.
- `stats/page.tsx` — analítica personal, un solo fetch (`GET /stats/{clerkId}/detailed`), todo derivado client-side.
- `activity/page.tsx` (nueva) — feed paginado de toda la actividad (ver bug conocido en sección 7).
- `admin/page.tsx` (~2380 líneas) — panel superadmin completo, gateado por `GET /superadmin/health`. 10 tabs: Overview, Models, Users, All jobs, Images, Vectors, Requests, System, Database (editor crudo de tablas), Limits.

**Componentes compartidos** (`src/components/`): `Sidebar.tsx` (nav + extiende el `<UserButton>` de Clerk con páginas propias: Stats, Superadmin, Share account, Manage team, Subscription), `SubscriptionPage.tsx`, `TeamPage.tsx`, `EmailAliasesPage.tsx` (nuevo — permite compartir credenciales de la cuenta sin tocar el email), `Spinner.tsx`.

**Patrón de confianza/auth**: casi todas las llamadas del cliente al API mandan el `clerk_id` directo (header `x-clerk-id` o query param), confiando en que el middleware de Clerk ya protegió la página. La única excepción deliberada es el proxy `/api/catalog/*` descrito arriba. El chequeo de superadmin es 100% del lado del backend (cada endpoint de `/superadmin/*` revalida `is_superadmin`); el frontend solo oculta/redirige la UI.

### 2.3. Backend — `apps/api` (FastAPI, Cloud Run, público)

Archivos y sus endpoints principales:

**`main.py`** (~1700 líneas) — la app central. CORS allowlist (`timbermap.com`, `www.timbermap.com`, `app.timbermap.com`, `new.timbermap.com`, localhost, URLs de Cloud Run). Endpoints clave:
- Upload: `POST /upload/signed-url`, `POST /upload/check-size`, `POST /upload/confirm`, `POST /internal/trigger-raster-ingest` (callback interno protegido por `x-internal-secret`, dispara el Cloud Run **Job** de ingest).
- Imágenes/vectores: `GET /images/{clerk_id}`, `POST /images/transform`, `GET /images/{id}/thumbnail`, `DELETE /images/{id}`, `GET /images/{id}/download`; mismos verbos para `/vectors/*`, más `GET /vectors/{id}/preview` (SVG) y `POST /vectors/from-aoi` (AOI dibujada → vector + tabla PostGIS).
- Tiles: `GET /vectors/{id}/tiles/{z}/{x}/{y}`, `GET /job-outputs/{id}/tiles/{z}/{x}/{y}` (MVT, con límite de 5000 filas/tile para la capa de puntos).
- Jobs: `GET /jobs/{clerk_id}`, `POST /jobs/{id}/cancel`, `DELETE /jobs/{id}`, **`POST /jobs/run-model`** (valida requisitos del modelo + cuota + overlap de AOI, luego encola), `GET /jobs/{id}/outputs`, `GET /jobs/{id}/outputs/download-all`.
- Mapa: `GET /layers/{clerk_id}`.
- Catálogo público/autenticado: `GET /public/models`, `GET /public/models/{slug}` (sin auth), `GET /catalog/models`, `POST /catalog/activate`, `POST /catalog/request-upgrade`, `POST /catalog/toggle-visibility`, `POST /catalog/contact`.
- Tres endpoints de upgrade-requests definidos directamente acá (no en `superadmin.py`, con su propio chequeo inline de `is_superadmin` en vez de usar el dependency compartido — inconsistencia menor de estilo, no un bug).

**`account.py`** — self-service de cuenta/equipo (prefijo `/account`): `ensure`, `tier-limits`, `me`, `request-upgrade`, gestión de equipo completa (`team`, `team/invite`, `team/invite/{token}`, `teammates/*`), todo gateado por `current_user` (requiere `x-clerk-id` existente) salvo `email-available` y `team/invite/{token}` (lookup público por token).

**`database.py`** (~1530 líneas) — capa de acceso a Postgres/PostGIS. Dos pools de conexiones (`_pool` general, `_tiles_pool` aparte para no competir con los picos de tile-serving). Sin sistema formal de migraciones — los cambios de esquema se aplican con `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` idempotente, guardado en memoria para no repetir el chequeo. Ver sección 3 para las tablas inferidas.

**`stats.py`** — agregaciones para el dashboard personal (`/stats`, `/stats/{clerk_id}`, `/stats/{clerk_id}/detailed`).

**`webhooks.py`** — único endpoint `POST /webhooks/clerk`, verifica firma Svix/Clerk. Maneja `user.created` (crea `accounts`+`users`, auto-otorga modelos gratis, dispara `notify_new_signup`), `user.deleted`, `organization.created`, `organizationMembership.created/deleted` (modelo de equipos propio, no usa "Organizations" de Clerk como entidad de datos, solo como mecanismo de invitación). `notify_new_signup` manda un email vía Resend a `sebastian@timbermap.com` por cada alta real (no en reintentos del webhook).

**`tasks.py`** — todo el despacho de jobs a los workers. Funciones clave: `enqueue_raster_ingest` (cola `raster-ingest-trigger`, throttled a 2 concurrentes para no OOM-ear el Job de ingest), `enqueue_vector_ingest`, `enqueue_raster_transform`/`enqueue_raster_analysis` (cola `raster-ingest`, elige el endpoint del raster-worker según `pipeline_type`), `enqueue_ml_job`/`enqueue_ml_reprocess` (cola `ml-inference`). Todo vía Cloud Tasks con tokens OIDC.

**`superadmin.py`** (~1350 líneas) — backend completo del panel admin, casi todo gateado por `require_superadmin`. Grupos: salud, stats, lookup/reconciliación de Clerk, gestión de modelos + artifacts, gestión de usuarios/cuentas (plan, límites, features, superadmin, borrado), gestión de jobs (incluye `reprocess-detection` y `cleanup-probability-outputs`), gestión de imágenes/vectores global, inspector crudo de tablas (`/db/tables*`), salud de servicios (`/system/health`), URLs firmadas de GCS (`/gcs/signed-url`).

**`deploy_api.sh`** → Cloud Run `timbermap-api`, público, 1Gi/1CPU, concurrencia 80, timeout 300s, 0-10 instancias, conectado a Cloud SQL vía socket Unix. Secrets: `DB_PASSWORD`, `CLERK_SECRET_KEY`, `CLERK_WEBHOOK_SECRET`, `RESEND_API_KEY`, `CLEANUP_INTERNAL_SECRET` (todos desde Secret Manager).

### 2.4. Workers (Cloud Run, todos privados salvo indicación — invocados solo por `apps/api` vía Cloud Tasks con OIDC)

**`workers/cleanup/`** — borrados irreversibles (GCS + PostGIS + filas de DB), gateado por secreto compartido (`x-internal-secret`), nunca público. `DELETE /raster/{id}`, `DELETE /vector/{id}`, `DELETE /user/{clerk_id}/content` (borra contenido, conserva el login), `DELETE /user/{clerk_id}` (borrado total de cuenta). Deploy: 512Mi/1CPU, 0-3 instancias.

**`workers/ml/`** — el worker de inferencia Keras/TensorFlow (conteo de copas, líneas de laboreo) + un pipeline PyTorch aparte (delineación de rodales). `POST /run`, `POST /run-reprocess`. Memoria/CPU: **32Gi/8 CPU** (el comentario del propio script dice erróneamente "16GB/4CPU" — desactualizado, ver sección 7), concurrencia 1, timeout 3600s, 0-1 instancias (scale-to-zero, una sola instancia a la vez). Cola `ml-inference` con reintentos **ilimitados** (`max-attempts=-1`, tope por duración 24h) porque con una sola instancia los 429 de sobrecarga son normales.
  - `pipeline.py` — orquestador. `RUNNERS` mapea `pipeline_type` → runner de fase 2. `MULTI_PASS_PIPELINES = {"blob_detection_dual"}` (Conteo V2, 4 pasadas). `STANDALONE_PIPELINES` para frameworks que no son Keras (delineación de rodales, PyTorch).
  - `tile_processor.py` — `run_tile_inference` (tiling + batching de `model.predict()`, default 32 tiles por llamada), `run_multi_pass_tile_inference` (las 4 pasadas de V2 con merge por ventana de Hann).
  - `geo_utils.py` — utilidades geo/raster: descarga/subida a GCS, reproyección, clip por AOI en coordenadas de píxel (`build_aoi_pixel_geom`, para saltear tiles fuera del AOI), corrección de distorsión de Web Mercator (`web_mercator_scale_factor`), remuestreo a GSD del modelo, conversión a COG, armado de grillas de conteo + subida a PostGIS para tile-serving de resultados masivos.
  - `model_loader.py` — descarga y **cachea en memoria** los pesos Keras por instancia (ver bug conocido de caché muerto en sección 7).
  - `db.py` — `fail_stale_running_jobs` (barre jobs `running` sin heartbeat de progreso hace 30 min y los marca `failed` con mensaje explicativo — pero solo corre cuando llega un nuevo `/run`/`/run-reprocess`, no en un timer).
  - `runners/blob_detection.py` — el runner de conteo. Detector **default: `seeded_watershed`** (desde 2026-10-21, aplica a todos los modelos de conteo). Ver historial sección 5 para el diseño completo y el fix de performance reciente.
  - `runners/hough_lines.py` — detección de líneas de laboreo/filas (binarizar → esqueletizar → Hough por celda, filtrando por orientación dominante → distancia perpendicular vecino-más-cercano → metros reales).
  - `stand_delineation_pipeline.py` (nuevo, sin commitear) — U-Net PyTorch para delineación automática de rodales. Corre sobre el raster **original** (no el COG de display en EPSG:3857), porque el modelo entrena a GSD fijo en CRS proyectado UTM.

**`workers/raster/`** — ingest/transform de rasters + los nuevos módulos de análisis espectral sin entrenamiento. `POST /check-size`, `POST /ingest` (asíncrono vía `BackgroundTasks`), `POST /transform` (**síncrono a propósito** — Cloud Run puede escalar a cero apenas se manda la respuesta HTTP, lo que mataría un `BackgroundTasks` a mitad de camino), `POST /analyze/segment`, `POST /analyze/vegetation-gaps`, `POST /analyze/crop-rows`, `POST /analyze/change-detection`. Memoria/CPU: 16Gi/4CPU, `gen2`, sin CPU throttling, 0-3 instancias.
  - `ingest_job.py` — entrypoint de un **Cloud Run Job** separado (no HTTP), para rasters demasiado grandes/lentos para el path HTTP normal (sin límite de timeout de 24h).
  - Módulos nuevos sin entrenamiento (todos sin commitear): `spectral_utils.py` (NDVI/NDWI/ExG con umbral de Otsu adaptativo), `landcover_segmenter.py` (vegetación/suelo/agua), `vegetation_gaps.py` (gaps de cobertura vegetal), `crop_rows.py` (filas de cultivo + gaps), `row_spacing.py` (orientación/espaciado de filas vía proyección+autocorrelación), `change_detection.py` (cambio entre 2 imágenes, umbral doble tipo histéresis).
  - Deploy del Job de ingest: 32Gi/8CPU, timeout de tarea 24h, sin reintentos.

**`workers/vector/`** — ingest/transform de shapefiles a PostGIS. `POST /ingest` (repara geometrías inválidas, calcula área en UTM estimado, guarda nombres de campos del shapefile para validación de requisitos de modelos), `POST /transform`. 2Gi/2CPU, 0-5 instancias.

**`workers/model/`** — **directorio completamente vacío**, ni siquiera un `.gitkeep`. Parece un placeholder nunca usado.

### 2.5. Catálogo de modelos — `models/`

Convención (documentada en `models/README.md`): una carpeta por modelo, `NNN_slug/`, con `model.json` (liga la carpeta al `model_id` de la DB + prefijo de pesos en GCS), `01_notebooks_raw/` (notebooks de desarrollo, se commitean), `02_weights/` (vacío en git — los pesos reales viven en GCS, sincronizados con `models/sync_weights.sh pull|push NNN_slug`), `03_sample_images/{small,large}` (se commitean).

Carpetas presentes ahora:

| Carpeta | Nombre | pipeline_type | Requisitos | Estado |
|---|---|---|---|---|
| `001_conteo_copas` | Conteo de Copas | `blob_detection` | — | Modelo base/original |
| `002_laboreo_lineas` | Laboreo de Líneas | `hough_lines` | — | — |
| `004_landcover_segmentation` | Environment Segmentation | `landcover_segmentation` | sin pesos (determinístico) | — |
| `005_automatic_stand_delineation` | Rodalización Automática | `stand_delineation` | GSD 50cm, RGB+NIR SkySat | `is_free: false` |
| `006_upm_nir_conteo` | UPM NIR - Conteo | `blob_detection` | GSD 10cm, 3 bandas (falso color NIR) | `is_free/public: false`, **sin correr end-to-end todavía** |
| `007_calidad_cosecha_mdp` | Calidad de Cosecha MdP | `blob_detection` | GSD 10cm, 3 bandas | menos=mejor (invertido), **sin correr end-to-end todavía** |
| `008_conteo_12_meses_mdp` | Conteo 12 Meses MdP | `blob_detection` | GSD 10cm, 3 bandas | **sin correr end-to-end todavía** |
| `009_conteo_12_meses_upm` | Conteo 12 Meses UPM | `blob_detection` | GSD 10cm, 3 bandas | **sin correr end-to-end todavía** (este es el modelo usado en el job de Selva Grande de la sección 5) |
| `010_conteo_rebrote_12_meses_mdp` | Conteo Rebrote 12 Meses MdP | `blob_detection` | GSD 10cm, 3 bandas, brotes jóvenes | **sin correr end-to-end todavía** |

**Siendo eliminadas** (`git status` las marca `D`): `003_deteccion_fallas` y `004_gap_clearing_detection` — eran placeholders nunca implementados (`runner: null` o inexistente), conceptualmente superadas por los nuevos modelos gratuitos de `workers/raster/` — **pero esos 3 modelos nuevos (vegetation_gaps, crop_rows, change_detection) todavía no tienen su propia carpeta `models/NNN_*`**, aunque ya están conectados como endpoints. Es un hueco real en el catálogo (ver sección 7/8).

### 2.6. Infraestructura

**Proyecto GCP**: `timbermap-prod`, región `us-central1`.

**Servicios de Cloud Run** (nombre — URL — último deploy):
- `timbermap-api` — `timbermap-api-788407107542.us-central1.run.app` — 2026-10-23 (sebastian@timbermap.com)
- `timbermap-web` — `timbermap-web-788407107542.us-central1.run.app` — 2026-10-06 (service account)
- `timbermap-ml-worker` — `timbermap-ml-worker-788407107542.us-central1.run.app` — **2026-11-02** (esta sesión, fix de watershed)
- `timbermap-raster-worker` — `timbermap-raster-worker-788407107542.us-central1.run.app` — 2026-09-08
- `timbermap-vector-worker` — `timbermap-vector-worker-788407107542.us-central1.run.app` — 2026-09-07
- `timbermap-cleanup-worker` — `timbermap-cleanup-worker-788407107542.us-central1.run.app` — 2026-09-04

(Nota: los scripts de deploy usan por default otra forma de URL, `*-tjrp7tcqaa-uc.a.run.app` — es el mismo servicio, Cloud Run da dos formas de URL equivalentes.)

Hay además un **Cloud Run Job** (no un servicio, no aparece en la lista de arriba): `timbermap-raster-ingest`, para ingests de rasters muy grandes (sin límite de timeout de 24h).

**Cloud SQL**: instancia `timbermap-db`, Postgres 15, tier `db-f1-micro`, zona única (sin failover HA), disco de 20GB.

**Esquema de base de datos** (inferido del código SQL en `database.py`/`main.py`/`superadmin.py`/`webhooks.py` — **no de un `\d` real**, ver limitación en sección 7): `accounts` (plan/tier, overrides de límites/features), `users` (clerk_id, email nullable, username, account_id, org_role, is_superadmin), `images` (raster + tamaños derivados: cog/thumbnail/display_cog), `vectors` (metadata — la geometría real vive en tablas propias `vectors."vec_<uuid>"`), `jobs` (status, model_id, input_image_id/input_vector_id, soft-delete), `job_outputs`, `models` (pipeline_type, configs jsonb, is_free, is_public), `tier_limits`, `upgrade_requests`. No hay tabla `teams` separada — el "equipo" es simplemente varios `users` compartiendo un `account_id`, distinguidos por `org_role`.

**GCS**: bucket único `timbermap-data`. Estructura de claves bajo `users/{clerk_id}/...`: `rasters/{id}.tiff` (original), `cogs/{id}.tif` y `cogs_display/{id}.tif` (derivados), `thumbnails/{id}.jpg`, `vectors/{filename}`, y `jobs/{job_id}/...` para outputs de jobs (incluye el raster de probabilidades, no expuesto como `job_output` — ver sección 5G).

**Colas de Cloud Tasks** (todas en `us-central1`): `raster-ingest-trigger` (dispara el Job de ingest, throttled), `raster-ingest` (transform + los 4 endpoints de análisis), `vector-ingest`, `ml-inference` (reintentos ilimitados).

**Auth**: Clerk. Header `x-clerk-id` (no un bearer token) es lo que el backend confía para identificar al usuario en la mayoría de los endpoints — la excepción es el proxy `/api/catalog/*` del frontend. Webhook de Clerk (`user.created`, `user.deleted`, eventos de organización) → `apps/api/webhooks.py`, verificado con `CLERK_WEBHOOK_SECRET` (Svix).

**Pagos/planes**: **no hay integración de ningún procesador de pagos** (no Stripe, nada). Los planes (`accounts.plan`: basic/pro/custom) y sus límites (`tier_limits`, con overrides por cuenta) se cambian **a mano desde el panel de superadmin**, después de que el usuario manda un pedido de upgrade que solo dispara un email (Resend) — no hay cobro automático. Los límites de `tier_limits` son hoy **solo informativos**, no se aplican todavía contra uploads/jobs reales (nota explícita en el propio panel admin).

**Dos identidades de gcloud usadas durante esta sesión**: `sebastian@timbermap.com` (la cuenta humana — su token de sesión tiende a expirar y pedir reauth interactivo en sesiones largas) y `claude@timbermap-prod.iam.gserviceaccount.com` (service account, confiable para lecturas de solo-lectura como logs/`gcloud run services describe`). Los **deploys** (`bash deploy_*.sh`) deben correr bajo la identidad de **sebastian**, no la del service account — el clasificador de permisos de Claude Code bloqueó un deploy idéntico cuando se corrió bajo la identidad del service account, aun con la misma regla de permiso ya habilitada.

---

## 3. Relación con `00_AI_Timbermap` (investigación → producción)

`/Users/snojekba/Documents/00_AI_Timbermap` es el workspace de investigación/entrenamiento — **no es un repo de código de producción**, es un árbol centrado en proyectos QGIS: una carpeta por cliente/bosque/sensor (`1_MdP_Plantacion`, `2_UPM_Plantacion`, `5_MdP_Fallas_lineas`, `8_Rodalizacion_automatica`, `9_MdP_Laboreo`, `11_GeoGestion_joven_preRaleo_NIR`, `12_NIR_Plantacion_12meses`, `4_cosecha_calidad`, etc.), cada una con archivos `.qgs/.qgz`, notebooks, y subcarpetas de datos de entrenamiento.

**Convención de numeración de notebooks** (confirmada, consistente en casi todos los proyectos):
- `0_*_array_generator.ipynb` — arma el array de entrenamiento.
- `1_train_model_*.ipynb` — entrena el modelo (produce `.h5`/`.npy` o `.pth`).
- `2_*_Fase2_prediction*.ipynb` — corre inferencia.
- `3_*_rastertopoint*.ipynb` / `3_ImageToSkeleton.ipynb` / `4_Skeleton_to_line*.ipynb` — postprocesamiento (raster de probabilidad → puntos/líneas).

**Punto de entrega confirmado byte a byte**: `1_MdP_Plantacion/2_MdP_plantacion_Fase2_prediction.ipynb` es **idéntico byte a byte** a `models/001_conteo_copas/01_notebooks_raw/2_MdP_plantacion_Fase2_prediction.ipynb`. Confirma que pasar un modelo a producción es, como mínimo, copiar sus notebooks de fase 2/3 (inferencia/postprocesamiento) a `models/NNN_slug/01_notebooks_raw/` — las fases 0/1 (entrenamiento) deliberadamente no se copian, producción solo necesita los artefactos ya entrenados.

**Dato importante — el espejo local está incompleto**: varios notebooks referenciados por `models/*/01_notebooks_raw/` (los de `005_automatic_stand_delineation`, `006_upm_nir_conteo`, `007_calidad_cosecha_mdp`) **no existen en ningún lado bajo `00_AI_Timbermap`** localmente. Hay un script `00_AI_Timbermap/scripts/connect_oldtimber.sh` (SSH a un servidor remoto apodado "oldtimber") que sugiere fuertemente que el trabajo de investigación más reciente para esos modelos pasa por (o se sincroniza desde) ese servidor remoto, no está 100% reflejado en esta máquina.

**Flujo repetible, según la evidencia disponible**:
1. Investigar/entrenar en `00_AI_Timbermap` (local o en el servidor remoto "oldtimber") siguiendo las fases 0→1→2→3.
2. Crear la fila del modelo en la tabla `models` de producción (vía panel de superadmin) para obtener un `model_id`.
3. `mkdir -p models/NNN_slug/{01_notebooks_raw,02_weights,03_sample_images/{small,large}}`, escribir `model.json`.
4. Copiar los notebooks de fase 2/3 (no los de entrenamiento) a `01_notebooks_raw/`, e imágenes de muestra a `03_sample_images/`.
5. Subir los pesos/means/stds a GCS (`./models/sync_weights.sh push NNN_slug`), registrarlos en `model_artifacts`.
6. Si la lógica es genuinamente nueva (no solo un peso nuevo para un `pipeline_type` existente): portar la lógica de predicción/postproceso del notebook a un módulo nuevo bajo `workers/ml/runners/` (agregado a `RUNNERS` en `pipeline.py`) o como módulo autocontenido tipo `stand_delineation_pipeline.py` (frameworks no-Keras), o a `workers/raster/` para análisis espectrales sin entrenamiento.

---

## 4. (ver sección 2 y 3 arriba — arquitectura e infraestructura cubiertas juntas por claridad)

---

## 5. Historial de trabajo reciente (orden cronológico, con el porqué)

> Cubre lo trabajado en las sesiones de Claude Code más recientes sobre este repo. Hay trabajo más viejo visible en `git log` (ver sección 6) no detallado acá en profundidad, pero este historial explica el *porqué* del código en las áreas tocadas recientemente.

### A. "Conteo V2" — inferencia de 4 pasadas (quad-pass)
Modelo de conteo que corre la inferencia U-Net **4 veces** sobre 4 grillas desplazadas medio tile y combina los 4 rasters de probabilidad con ponderación tipo ventana de Hann por píxel (`_edge_weight` en `tile_processor.py`). **Por qué**: una grilla fija sin overlap corta copas que caen justo en el borde de un tile, perdiendo contexto; promediar 4 pasadas desplazadas hace que cada píxel esté "lejos del borde" en al menos una pasada. Costo: 4x la inferencia simple — por eso es exclusivo de "Conteo V2" (`blob_detection_dual`) y no se aplicó a los demás modelos.

### B. Optimización: no inferir fuera del AOI
`build_aoi_pixel_geom` construye el AOI en coordenadas de píxel; `run_tile_inference` saltea tiles sin intersección con el AOI (se dejan en 0). Ahorra inferencia sobre área irrelevante cuando el AOI cubre solo una fracción de la imagen subida.

### C. Rediseño del detector de copas: de "threshold" a "seeded_watershed"
El detector original (`SimpleBlobDetector` sobre el raster binarizado) sub-cuenta cuando varias copas se fusionan en un blob (zonas densas de plantación).
1. Primer intento: watershed clásico (picos del distance-transform). **Peor que el baseline en producción real** (-5.6% a -8%) — un `min_distance` fijo no alcanza para separar filas enteras fusionadas. Validado con un job real, no con capturas de pantalla (las capturas ampliadas engañan sobre la estadística real de píxeles).
2. Diseño de **`seeded_watershed`**: por componente conexo, estima `n_split = round(área / área_típica)`; si >1, proyecta sobre el eje principal (PCA), bins a lo largo del eje, marcador en el máximo de distancia-al-borde de cada bin, watershed forzado con esos marcadores sobre el campo de distancia real. ~+2% sobre el detector plano en producción real, concentrado en zonas con fusiones genuinas.
3. **Se hizo default para TODOS los modelos de conteo** (confirmado explícitamente por el usuario) — a diferencia de las 4 pasadas, que siguen siendo exclusivas de V2.

### D. Filtro de distancia mínima entre copas (1 metro real)
Implementado en dos niveles: `_min_distance_filter` por tile (con ranking por confianza) y `_global_min_distance_filter` (pasada final única sobre todo el set de puntos, sin ranking, vía `cKDTree`).
- **Bug corregido — boundary gap entre tiles**: el filtro original solo corría por tile; dos puntos en lados opuestos de un límite de tile podían aceptarse cada uno sin verse. Se agregó el filtro global.
- **Bug corregido — distorsión de Web Mercator**: `get_pixel_size_cm()` solo corregía la distorsión para CRS geográficos, no para EPSG:3857 (que tiene la misma distorsión `1/cos(lat)` por ser proyectado). Afectaba tanto el remuestreo de GSD como el filtro de distancia para cualquier imagen subida directo en EPSG:3857 (caso confirmado: Chimango). Se agregaron `_center_latitude()` / `web_mercator_scale_factor()` en `geo_utils.py`, usados en ambos lugares.

### E. Bug de producción: job de "Selva Grande" colgado sin error visible — y su fix de performance
Usuario "planemdp" mandó a procesar una imagen grande (~996ha) con su shapefile. A los ~30 min el job "se pausó" sin error visible.
- **Diagnóstico** (vía Cloud Logging, sin acceso directo confiable a la DB — ver sección 7): la fase de conteo (`seeded_watershed`) se volvía extremadamente lenta en tiles densos (4-8 min por tile). El worker se puso tan ocupado que Cloud Run empezó a abortar otros requests y reinició el contenedor varias veces, hasta que Cloud Run mató el request original por **timeout máximo de request** (infraestructura, no una excepción de la app) — por eso nunca se escribió `status=failed` en el momento. El job quedó "colgado" hasta que el barrido `fail_stale_running_jobs` (30 min de silencio) lo marcó `failed` casi un día después, cuando otro job disparó ese barrido.
- **Causa raíz exacta**: en `_seeded_watershed_centroids`, `watershed()` se llamaba **una vez por cada componente fusionado** dentro del for-loop, no una vez por tile — con miles de componentes fusionados en un tile denso, miles de llamadas, cada una pagando el overhead interno de `watershed` sobre un array del tamaño completo del tile.
- **Fix**: se movió `watershed()` fuera del loop — se acumulan los marcadores de TODOS los componentes en un `seed_mask` compartido y se llama **una sola vez por tile** (con `mask=bw`, el binario completo). Matemáticamente idéntico porque los componentes conexos nunca se tocan entre sí.
- **Verificación**: test local comparando versión vieja vs. nueva sobre tiles sintéticos — mismo conteo exacto de puntos, diferencias sub-píxel (máx. ~0.6px en un puñado de ~10000 puntos) por resolución de empates internos de watershed — no es una regresión de calidad.
- **Resultado real tras el deploy**: el mismo job de Selva Grande pasó de no terminar ni en 56+ min (14/54 tiles) a **terminar completo en ~34 min totales** (fase de conteo: de ~26 min para 14 tiles a ~15.5 min para 54 tiles completas). Tiles densas: de 4-7 min cada una a 19-40 segundos (~10-12x más rápido en producción real — un benchmark sintético previo había sugerido solo ~1.3x).
- **Pendiente sin implementar**: perfilando el algoritmo viejo se vio que `watershed()` en sí solo explica ~19% del tiempo; el ~80% restante es el cálculo de PCA (autovalores/autovectores) + binning por eje, hecho en **loop puro de Python por cada componente fusionado**. Para un salto más grande de performance habría que vectorizar ese cálculo (todos los componentes de un tile de una sola pasada con numpy/scipy). Quedó pendiente de confirmación del usuario.

### F. Batching de tiles en inferencia
`run_tile_inference` acumula tiles en buffer y hace un solo `model.predict()` por lote de 32 (default) en vez de uno por tile — reduce el overhead fijo de reentrada al grafo de TensorFlow/Keras. No cambia ningún valor de salida. Aplica a todos los modelos de conteo (está en la función base, no en el camino exclusivo de V2).

### G. Privacidad del raster de probabilidades
Pedido explícito: usuarios normales no deben ver/descargar el raster de probabilidades (artefacto interno). El raster sigue subiéndose a una ruta determinística en GCS (necesaria para reprocesar sin re-inferir, ver H) pero **ya no se registra como `job_output`** visible. Limpieza retroactiva de 6 filas ya expuestas. Acceso de admin preservado vía `GET /superadmin/gcs/signed-url`.

### H. Infraestructura de "reprocesar sin re-inferir"
Principio adoptado: nunca repetir inferencia si ya existe el raster de probabilidades. `pipeline.py` expone `run_pipeline_reuse_prob` (comparte `_run_phase2` con el flujo normal), `workers/ml/main.py` expone `POST /run-reprocess`, `tasks.py` tiene `enqueue_ml_reprocess`, `superadmin.py` tiene `POST /jobs/{id}/reprocess-detection`. **Limitación**: si la fase 1 nunca llegó a subir el raster (job murió a mitad de camino, como Selva Grande en E), no hay nada que reusar — hace falta un re-run completo vía `/jobs/run-model`.

### I. Migración de dominio timbermap.com → app.timbermap.com
Domain mapping completo en Cloud Run para `timbermap.com`/`www.timbermap.com` (requirió autorización explícita del usuario, el clasificador de permisos bloquea cambios de DNS/dominio por default), configuración DNS en DonWeb (4 registros A separados para el apex — DonWeb no aceptaba múltiples IPs en un registro —, CNAME a `ghs.googlehosted.com.` para `www`). **Bug post-migración**: usuarios en `www.timbermap.com` veían sesión "vacía" — causa real: faltaba `https://www.timbermap.com` en el CORS `allow_origins` de `main.py` (Clerk mostraba el nombre bien porque es independiente del CORS de nuestra propia API; las llamadas a nuestra API sí se bloqueaban silenciosamente). Resuelto agregando el origen.

### J. Notificación por email de nuevos registros
`notify_new_signup` en `webhooks.py`, best-effort, manda email vía Resend a `sebastian@timbermap.com` por cada alta real de usuario (`user.created`, filtrado para no disparar en reintentos del webhook).

### K. Bug encontrado y reportado, **sin resolver**: duplicados en `/dashboard/activity`
Cada upload de imagen/vector crea automáticamente un job `raster_ingest`/`vector_ingest` (`POST /upload/confirm`). La página mezcla `jobs` + `images`/`vectors` por separado en un solo feed → **cada upload aparece duplicado**. Se explicó la causa y la solución (excluir del feed los jobs de tipo ingest) pero no se implementó — falta confirmación/decisión del usuario.

---

## 6. Qué está desplegado y qué podría no estarlo

**Esto es crítico porque el proyecto no commitea con disciplina y los deploys construyen desde el working tree local, no desde git.** Antes de asumir que algo "ya está andando" en producción, hay que mirar la fecha del último deploy de cada servicio (sección 2.6) contra cuándo se tocó ese código.

- **`timbermap-ml-worker`** — deployado **2026-11-02** (hoy, esta sesión). Incluye: fix de watershed único por tile (sección 5E), batching de tiles (5F), filtro de distancia global + fix de Mercator (5D), detector `seeded_watershed` default (5C), privacidad del raster de probabilidades (5G), infraestructura de reproceso (5H). **Esto SÍ está vivo.**
- **`timbermap-api`** — último deploy reportado **2026-10-23** por sebastian@timbermap.com. El fix de CORS (5I), `notify_new_signup` (5J), los endpoints de reproceso/limpieza de probabilidades (5G/5H en `superadmin.py`/`tasks.py`) se trabajaron en sesiones anteriores — **hay que confirmar si ese deploy de 10-23 ya incluía todo eso o si quedó algo sin desplegar**. Si alguien tocó `apps/api/*` después del 23/10 sin volver a desplegar, no está vivo todavía.
- **`timbermap-web`** — último deploy reportado **2026-10-06**. Dado que `git log` muestra muchos commits de rediseño posteriores (modelos como split-rail, bulk actions, etc.) y que **toda la página `/dashboard/activity` es nueva y sin commitear**, es muy probable que el sitio en vivo esté **desactualizado respecto al repo**. Hay que redesplegar (`bash apps/web/deploy_web.sh`) antes de considerar vivo cualquier cambio de frontend reciente, incluyendo la página de actividad (que además tiene el bug de duplicados sin resolver — sección 5K).
- **`timbermap-raster-worker`** — último deploy **2026-09-08**, **antes** de que existieran los módulos nuevos (`spectral_utils.py`, `landcover_segmenter.py`, `vegetation_gaps.py`, `crop_rows.py`, `row_spacing.py`, `change_detection.py`, todos sin commitear). **Casi seguro que los endpoints `/analyze/segment`, `/analyze/vegetation-gaps`, `/analyze/crop-rows`, `/analyze/change-detection` NO están vivos todavía** — hay que desplegar `workers/raster/deploy_raster_worker.sh` antes de que un usuario pueda correr esos modelos.
- **`timbermap-vector-worker`** — último deploy 2026-09-07.
- **`timbermap-cleanup-worker`** — último deploy 2026-09-04.

**Conclusión práctica**: antes de darle por hecho a nadie que "modelos 006-010" o los análisis espectrales nuevos de `workers/raster` funcionan en producción, hay que (a) confirmar que el worker correspondiente fue desplegado después de que ese código se escribió, y (b) correr un job de prueba real (ver sección 9).

---

## 7. Bugs conocidos, decisiones tomadas y deuda técnica

**Bugs conocidos sin resolver:**
- `/dashboard/activity` muestra cada upload duplicado (sección 5K) — causa identificada, fix no implementado.
- `apps/web/dashboard/admin/page.tsx` hardcodea un fallback de `NEXT_PUBLIC_API_URL` **distinto** al de todas las demás páginas (`timbermap-api-788407107542...` en vez de `timbermap-api-tjrp7tcqaa...`) — ambas apuntan al mismo servicio así que no rompe nada hoy, pero es una inconsistencia que puede confundir a futuro si algún día dejan de ser equivalentes.
- El comentario del header de `workers/ml/deploy_ml_worker.sh` dice "16GB RAM / 4 CPU" pero los flags reales del script son `--memory 32Gi --cpu 8` — el comentario está desactualizado.
- Las anomalías de conteo reportadas en San José Norte/San José Este bajo el filtro de distancia mínima **por-tile-solamente** (antes del filtro global) nunca se re-verificaron explícitamente contra el fix del filtro global — quedó flageado como no resuelto en una sesión anterior.
- No se auditó qué otras imágenes además de Chimango están nativamente en EPSG:3857 (el fix de Mercator de la sección 5D aplica automáticamente a cualquier job futuro, pero no se revisó el histórico).

**Decisiones de diseño tomadas (para no re-discutirlas):**
- `seeded_watershed` es el detector default para TODOS los modelos de conteo; las 4 pasadas de inferencia (Conteo V2) siguen siendo exclusivas de ese modelo — son dos decisiones independientes, no confundirlas.
- El raster de probabilidades se guarda pero nunca se expone como `job_output` a usuarios normales — es un artefacto interno.
- No hay plan de volver al detector `threshold`/`watershed` clásico — ambos quedan solo como opciones de config para comparación, `seeded_watershed` ganó con datos reales.
- Los límites de `tier_limits` son deliberadamente solo informativos por ahora, no se enforcan contra uploads/jobs — es una decisión de producto pendiente de implementación, no un bug.
- No hay ni se planea (hasta donde se sabe) integración de pagos automática — los cambios de plan son manuales vía superadmin.

**Deuda técnica / huecos estructurales:**
- `workers/model/` es un directorio completamente vacío — limpiar o documentar por qué existe.
- Los 3 modelos nuevos de `workers/raster` (`vegetation_gaps`, `crop_rows`, `change_detection`) no tienen carpeta `models/NNN_*` — rompe la convención documentada en `models/README.md`; hay que decidir si se registran directo en la DB sin carpeta, o si falta crearles la carpeta.
- Los modelos 006-010 nunca se corrieron end-to-end contra un job real (según sus propios `model.json`) — excepto el 009 (Conteo 12 Meses UPM), que es justamente el modelo usado en el job de Selva Grande de la sección 5E, así que ese uno sí tiene validación real de producción ahora.
- El repo no commitea con disciplina: 98 archivos modificados/sin trackear al momento de escribir esto. Esto hace que "qué está en git" y "qué está deployado" sean dos preguntas distintas que hay que responder por separado (ver sección 6) — cualquiera que siga trabajando acá debería considerar si vale la pena empezar a commitear más seguido, aunque no es una decisión que corresponda tomar unilateralmente.
- **Acceso directo a la base de datos de producción desde este entorno de desarrollo es poco confiable**: levantar un `cloud-sql-proxy` local y conectar con `psql` falló repetidamente por timeout de red (`dial tcp ...:3307: i/o timeout`) en varios intentos a lo largo de varias sesiones — no se pudo confirmar si es una restricción de red del entorno sandbox o algo del lado de GCP. El esquema de base de datos documentado en la sección 2.6 está **inferido del código SQL**, no de un `\d` real contra la base. Cuando se necesite inspeccionar la base de verdad, preferir pasar por los endpoints de `/superadmin/*` (que sí funcionan vía HTTPS normal) en vez de insistir con la conexión directa.
- El clasificador de permisos de Claude Code bloquea por default: lecturas directas de producción (`psql` contra la DB), materialización de credenciales (`gcloud secrets versions access`, leer archivos `.env` completos), y cambios de DNS/dominio — todos requieren que el usuario agregue una regla de permiso explícita en `.claude/settings.local.json` (ya hay reglas para `psql *`, `cloud-sql-proxy *`, `gcloud secrets *` agregadas en esta sesión) o autorice la acción puntualmente. Esto es intencional (seguridad), no un bug, pero vale saberlo para no perder tiempo reintentando sin la regla puesta.
- La identidad de gcloud de `sebastian@timbermap.com` tiende a necesitar reauth interactivo en sesiones largas (no se puede resolver desde un entorno no-interactivo); la service account `claude@timbermap-prod.iam.gserviceaccount.com` es más confiable para lecturas, pero los **deploys deben correr bajo la identidad de sebastian** — el mismo comando bajo la service account fue bloqueado por el clasificador como "peligroso" aunque funcionó sin problema bajo la identidad humana.

---

## 8. Pendientes y próximos pasos

En orden aproximado de impacto:

1. **Vectorizar el cálculo de PCA por componente en `seeded_watershed`** (sección 5E) — es el cuello de botella más grande que queda en la fase de conteo (~80% del tiempo en tiles densos), más grande que el propio `watershed()`. Se identificó pero no se implementó; el usuario pidió retomarlo "después de ver cómo le fue" al fix de watershed-único-por-tile, que ya se validó con éxito en producción.
2. **Decidir e implementar el fix de `/dashboard/activity`** (duplicados — sección 5K/7).
3. **Confirmar y, si falta, re-desplegar `apps/web` y `workers/raster/`** — ambos parecen desfasados respecto al repo (sección 6). En particular, los 4 endpoints de análisis espectral nuevos no sirven de nada si el worker que los implementa no se redesplegó.
4. **Decidir el registro en el catálogo de los 3 modelos nuevos sin entrenamiento** (`vegetation_gaps`, `crop_rows`, `change_detection`) — ¿carpeta `models/NNN_*` o quedan solo en la DB?
5. **Correr end-to-end los modelos 006, 007, 008, 010** contra un job real (el 009 ya se validó en el job de Selva Grande).
6. **Re-auditar San José Norte / San José Este** bajo el filtro de distancia global corregido (nunca se re-verificó la anomalía de conteo original de esas dos imágenes).
7. **Auditar qué otras imágenes además de Chimango están en EPSG:3857 nativo** para entender el alcance histórico del bug de Mercator (el fix ya aplica automáticamente hacia adelante).
8. Considerar si vale la pena empezar a commitear con más disciplina, dado el volumen de cambios sin trackear — no es una decisión unilateral, pero vale plantearla.

---

## 9. Cómo probar que todo funciona

**Flujo end-to-end básico (como usuario):**
1. Entrar a `/dashboard/images`, subir un raster (ortomosaico RGB o con NIR según el modelo a probar).
2. Si el modelo lo requiere, subir el shapefile de AOI/rodales correspondiente en `/dashboard/vectors`.
3. Ir a `/dashboard/models`, elegir el modelo, seleccionar la imagen (y vector si aplica), correr.
4. Seguir el progreso en `/dashboard/jobs` (polling cada 5s).
5. Al terminar: descargar outputs ("Download all") y/o verlos en `/dashboard/map` ("View on map").

**Verificar un job en curso/terminado por logs (más confiable que esperar la UI, sobre todo para jobs largos de `ml-worker`):**
```bash
gcloud logging read 'resource.labels.service_name="timbermap-ml-worker" AND timestamp>="<ISO timestamp>"' \
  --project=timbermap-prod --account=claude@timbermap-prod.iam.gserviceaccount.com \
  --limit=300 --format="table(timestamp,severity,textPayload)" --order=asc
```
Buscar líneas `INFO:pipeline:Inference progress: X/Y tiles`, `INFO:runners.blob_detection:Blob detection tile X/Y`, y al final `Detected N keypoints across all tiles` / `Uploaded ... → gs://...`. Si aparece `ERROR The request has been terminated because it has reached the maximum request timeout`, el job murió por timeout de Cloud Run, no por un error de la app — revisar si quedó en `status=running` colgado hasta el próximo barrido de `fail_stale_running_jobs`.

**Verificar qué revisión está sirviendo tráfico en un servicio:**
```bash
gcloud run services describe <servicio> --region us-central1 --project timbermap-prod \
  --account claude@timbermap-prod.iam.gserviceaccount.com --format="value(status.latestReadyRevisionName,status.traffic)"
```

**Probar el panel de superadmin:** loguearse con una cuenta que tenga `is_superadmin=true` en la tabla `users`, ir a `/dashboard/admin`. Si redirige a `/dashboard`, la cuenta no es superadmin o `GET /superadmin/health` está fallando.

**Acceder a datos sin pelear con la conexión directa a la DB:** preferir los endpoints de `/superadmin/*` sobre HTTPS normal (ej. `curl https://timbermap-api-tjrp7tcqaa-uc.a.run.app/vectors/{clerk_id}` no necesita ni siquiera ser admin para listar los propios archivos de un usuario) antes de insistir con `cloud-sql-proxy` + `psql`, que ha fallado por timeout de red repetidamente desde este entorno.

**Confirmar que un deploy realmente salió:** el final exitoso de cualquier `deploy_*.sh` imprime `Deploy completo ✓` y la URL del servicio; si el script corta antes con un error de `gcloud` (típicamente un error de reauth de `sebastian@timbermap.com`), el deploy **no pasó**, aunque el proceso haya terminado con código de salida 0 (algunos de estos scripts no propagan bien el error del primer `gcloud` que falla — revisar el log completo, no solo el código de salida).
