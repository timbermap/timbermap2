# Anotación: capas de referencia y descartar celdas por polígono (2026-11-27)

## Qué hace
- En la vista general del modo anotación aparece **Capas de referencia** con los vectores
  de Vectors del anotador y de cualquier usuario de la cuenta dueña del job.
- Se dibujan **arriba de la imagen y abajo de los puntos del modelo y la grilla**.
  Por defecto solo contorno; por capa: color, opacidad y relleno opcional. Lo elegido se
  recuerda por job en el navegador.
- **Descartar celdas…** (solo capas de polígonos): click en un polígono → muestra cuántas
  celdas tienen ≥50 % (de su parte dentro del AOI) adentro → confirmar. Las celdas
  **lista no se tocan**; las ya descartadas se informan. Se reabren una por una como siempre.
  Esc o Cancelar sale del modo.

## Archivos
- apps/api/annotation.py (agregado al final, nada existente cambió)
  - GET /annotation/reference-vectors?job_id=
  - GET /annotation/jobs/{job}/ref-vectors/{vector}/{z}/{x}/{y}?clerk_id= (MVT, source-layer 'layer')
  - POST /annotation/jobs/{job}/discard-in-polygon {vector_id, lon, lat, dry_run}
    (crea la fila annotation_cells si no existía, con prod_count = conteo del modelo de esa celda)
- apps/web/src/components/annotation/AnnotationMode.tsx

Sin migraciones. Typecheck del componente OK (tsc strict); la API no se pudo probar contra la base.

## Backup
_archivo/_backup_anotacion_capas_ref_20261127/ (versiones anteriores de los dos archivos).
