# Aviso claro cuando falla la ingesta de una imagen (12/11/2026)

Antes: el cliente veía el error crudo de GDAL ("no affine transformation and no GCPs", "JPEGLib: Not a JPEG file: starts with 0x00 0x00").
Ahora ve un mensaje en castellano; el error crudo queda en los logs y en `images.error_detail` (solo admin/DB).

## Archivos cambiados (originales en `_backup_ingesta_aviso/…/*.bak`)
| Archivo | Cambio |
|---|---|
| `workers/raster/ingest_errors.py` (NUEVO) | Textos para el usuario, `friendly_ingest_error()` (mapea errores GDAL) y `validate_georeferencing()` (sin CRS/geotransform y sin GCPs → falla al toque). |
| `workers/raster/ingest_job.py` | Valida georreferencia apenas baja el archivo; en error guarda el texto amigable en `jobs.message` e `images.error_message`, el crudo en `images.error_detail` + logs. Crea las 2 columnas si no existen. |
| `workers/raster/main.py` | Lo mismo en `/ingest` del worker (camino legacy). |
| `apps/api/database.py` | Columnas `error_message`/`error_detail` en `ensure_derived_size_columns`; `get_images` devuelve `error_message`. |
| `apps/web/src/app/dashboard/images/page.tsx` | Imagen "failed": tooltip en el badge + texto rojo corto debajo. |

## Mensajes
- Sin georreferencia (caso Paul, 06/11): "La imagen no está georreferenciada (no tiene coordenadas). Subí un GeoTIFF; si tenés el JPG con su archivo .jgw/.aux.xml, convertilo antes a GeoTIFF (…)".
- Archivo dañado (caso planemdp El Aguila): "El archivo está dañado o incompleto (bloques internos ilegibles). Volvé a exportar el ortomosaico, idealmente con compresión LZW o DEFLATE."
- Extras: demasiado grande / sin memoria-disco / formato no reconocido / genérico.

## Ojo: sidecars (.jgw)
El uploader **no** soporta subir el .jgw junto al .jpg: cada archivo recibe un nombre UUID propio en GCS y su propia fila + ingesta, y el selector solo acepta `.tif/.tiff/.geotiff`. Por eso el mensaje pide convertir a GeoTIFF. (GDAL sí leería el .jgw/.aux.xml si estuvieran al lado del archivo con el mismo nombre.)

## Pruebas locales (ingest_job.main() real, DB/GCS simulados)
- JPG sintético sin georreferencia → falla en la validación temprana con el mensaje de georreferencia ✓
- TIFF JPEG con un tile puesto en ceros → "archivo dañado" ✓ (también probado contra la salida real de gdalwarp)
- GeoTIFF bueno → ready, sin cambios ✓
- JPG + .jgw + .aux.xml → pasa la validación ✓
- `tsc --noEmit` web sin errores. No hay tests/lint configurados en el repo.

## Deploy
`./deploy_ingesta_aviso.sh` (desde la raíz; usa sebastian@timbermap.com).
