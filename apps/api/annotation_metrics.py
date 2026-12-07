"""Métricas de una celda anotada: modelo (prod) vs anotación.

Emparejamiento uno a uno a ≤ MATCH_DIST_M metros, greedy por distancia creciente
(con pocas decenas/centenas de puntos por celda da lo mismo que el óptimo
salvo empates raros). TP = pares; FP = puntos del modelo sin par; FN = copas
anotadas sin par. Precisión = TP/modelo, recall = TP/anotación.
Puro Python (la API no tiene numpy/scipy)."""
from __future__ import annotations

import math
from typing import Iterable

# Distancia máxima de emparejamiento modelo ↔ anotación para P/R/F1. ÚNICA
# fuente: la usan las métricas de cada celda, el visor (la lee de la API) y el
# recálculo perezoso de métricas guardadas con otra distancia (match_m).
MATCH_DIST_M = 1.0
MATCH_M = MATCH_DIST_M          # alias viejo
# Descarga de ronda: se excluyen (QGIS y npy) las celdas listas con menos de
# esta fracción de su área dentro del AOI. Siguen existiendo y se anotan igual.
MIN_AOI_FRACTION_EXPORT = 0.5
DUPLICATE_M = 0.5
COUNT_FAR_PCT = 30.0         # |modelo − anotación| / anotación > 30 % → alerta
DENSITY_LOW, DENSITY_HIGH = 0.6, 1.5   # vs mediana de las vecinas listas
# Banda de borde: se pueden marcar copas hasta BAND_M fuera de la celda (radio
# máx. del disco del Fase 0 = 5 px ≈ 0,5 m a 10 cm, + margen). Cuentan para la
# máscara (su disco entra en parte a la celda) pero NO para P/R de esta celda.
BAND_M = 1.0
CROSS_CELL_DEDUP_M = 0.5


def _to_m(points: Iterable, lat0: float):
    kx = 111_320.0 * math.cos(math.radians(lat0)); ky = 110_540.0
    return [(p[0] * kx, p[1] * ky) for p in points]


def _pairs_within(a, b, r):
    """(d, i, j) para todos los pares a[i]–b[j] a ≤ r (hash por celdas de r)."""
    grid: dict = {}
    for j, (x, y) in enumerate(b):
        grid.setdefault((int(x // r), int(y // r)), []).append(j)
    out = []
    for i, (x, y) in enumerate(a):
        cx, cy = int(x // r), int(y // r)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in grid.get((cx + dx, cy + dy), ()):
                    d = math.hypot(x - b[j][0], y - b[j][1])
                    if d <= r:
                        out.append((d, i, j))
    return out


def match_sets(prod_ll, ann_ll, r=None):
    """Índices emparejados (uno a uno, greedy por distancia) de cada lado."""
    r = MATCH_DIST_M if r is None else r
    if not prod_ll or not ann_ll:
        return set(), set()
    lat0 = (prod_ll + ann_ll)[0][1]
    a, b = _to_m(prod_ll, lat0), _to_m(ann_ll, lat0)
    used_a, used_b = set(), set()
    for d, i, j in sorted(_pairs_within(a, b, r)):
        if i not in used_a and j not in used_b:
            used_a.add(i); used_b.add(j)
    return used_a, used_b


def match(prod_ll, ann_ll, r=None):
    return len(match_sets(prod_ll, ann_ll, r)[0])


def duplicates(ann_ll, r=DUPLICATE_M) -> int:
    if len(ann_ll) < 2:
        return 0
    m = _to_m(ann_ll, ann_ll[0][1])
    return sum(1 for d, i, j in _pairs_within(m, m, r) if i < j)


def cell_metrics(prod_ll: list, ann_ll: list, n_ann_total: int | None = None) -> dict:
    """prod_ll/ann_ll: solo dentro del AOI (para P/R). n_ann_total: todos los
    puntos anotados de la celda (para la alerta de celda lista vacía)."""
    n_p, n_a = len(prod_ll), len(ann_ll)
    tp = match(prod_ll, ann_ll)
    prec = tp / n_p if n_p else None
    rec = tp / n_a if n_a else None
    f1 = (2 * prec * rec / (prec + rec)) if prec and rec else (0.0 if (n_p or n_a) else None)
    diff = ((n_p - n_a) / n_a * 100) if n_a else None
    dup = duplicates(ann_ll)
    alerts = []
    if (n_a if n_ann_total is None else n_ann_total) == 0:
        alerts.append("lista_sin_puntos")
    if dup:
        alerts.append("duplicados")
    if diff is not None and abs(diff) > COUNT_FAR_PCT:
        alerts.append("conteo_lejos_del_modelo")
    r4 = lambda v: None if v is None else round(v, 4)
    return {"n_prod": n_p, "n_ann": n_a, "tp": tp, "fp": n_p - tp, "fn": n_a - tp,
            "precision": r4(prec), "recall": r4(rec), "f1": r4(f1),
            "count_diff_pct": None if diff is None else round(diff, 1),
            "duplicates": dup, "alerts": alerts, "match_m": MATCH_DIST_M,
            "prod": [[round(x, 7), round(y, 7)] for x, y in prod_ll]}


def aggregate(ms: list[dict]) -> dict:
    """Micro-promedio (suma de TP/FP/FN) sobre varias celdas."""
    tp = sum(m["tp"] for m in ms); n_p = sum(m["n_prod"] for m in ms); n_a = sum(m["n_ann"] for m in ms)
    prec = tp / n_p if n_p else None; rec = tp / n_a if n_a else None
    f1 = (2 * prec * rec / (prec + rec)) if prec and rec else None
    r4 = lambda v: None if v is None else round(v, 4)
    return {"cells": len(ms), "n_prod": n_p, "n_ann": n_a, "tp": tp, "precision": r4(prec), "recall": r4(rec),
            "f1": r4(f1), "count_diff_pct": round((n_p - n_a) / n_a * 100, 1) if n_a else None}


def density_outliers(cells: list[dict]) -> set:
    """cells: {id, job_id, ix, iy, n_ann} (solo listas). Devuelve ids cuya
    cantidad anotada se aparta de la mediana de sus vecinas listas (≥3)."""
    import statistics
    by = {(c["job_id"], c["ix"], c["iy"]): c for c in cells}
    out = set()
    for c in cells:
        nb = [by.get((c["job_id"], c["ix"] + dx, c["iy"] + dy)) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if dx or dy]
        nb = [v["n_ann"] for v in nb if v]
        if len(nb) < 3:
            continue
        med = statistics.median(nb)
        if med > 0 and not (DENSITY_LOW <= c["n_ann"] / med <= DENSITY_HIGH):
            out.add(c["id"])
    return out


def metrics_stale(m) -> bool:
    """True si las métricas guardadas se calcularon con otra distancia."""
    return bool(m) and m.get("match_m") != MATCH_DIST_M


def cell_metrics_band(prod_in: list, prod_band: list, ann_in: list, ann_band: list, n_ann_total: int) -> dict:
    """Como cell_metrics, pero con banda de borde: solo cuentan los puntos
    DENTRO de la celda (modelo y anotación), y el emparejamiento puede cruzar
    el borde (copa del modelo adentro ↔ copa anotada en la banda = acierto)."""
    P = list(prod_in) + list(prod_band); Aa = list(ann_in) + list(ann_band)
    mp, ma = match_sets(P, Aa)
    n_p, n_a = len(prod_in), len(ann_in)
    tp_p = sum(1 for i in mp if i < n_p)          # copas del modelo (adentro) confirmadas
    tp_a = sum(1 for j in ma if j < n_a)          # copas anotadas (adentro) que el modelo tenía
    prec = tp_p / n_p if n_p else None
    rec = tp_a / n_a if n_a else None
    f1 = (2 * prec * rec / (prec + rec)) if prec and rec else (0.0 if (n_p or n_a) else None)
    diff = ((n_p - n_a) / n_a * 100) if n_a else None
    dup = duplicates(list(ann_in) + list(ann_band))
    alerts = []
    if n_ann_total == 0:
        alerts.append("lista_sin_puntos")
    if dup:
        alerts.append("duplicados")
    if diff is not None and abs(diff) > COUNT_FAR_PCT:
        alerts.append("conteo_lejos_del_modelo")
    r4 = lambda v: None if v is None else round(v, 4)
    return {"n_prod": n_p, "n_ann": n_a, "n_ann_band": len(ann_band), "n_prod_band": len(prod_band),
            "tp": tp_p, "tp_prod": tp_p, "tp_ann": tp_a, "fp": n_p - tp_p, "fn": n_a - tp_a,
            "precision": r4(prec), "recall": r4(rec), "f1": r4(f1),
            "count_diff_pct": None if diff is None else round(diff, 1), "duplicates": dup, "alerts": alerts,
            "match_m": MATCH_DIST_M, "band_m": BAND_M,
            "prod": [[round(x, 7), round(y, 7)] for x, y in prod_in]}


def dedupe_cross_cells(points: list) -> list:
    """points: [{lon, lat, cell, inner, ...}]. Una copa marcada en la banda de
    una celda y también (adentro) en la vecina se exporta UNA vez: se recorren
    primero los puntos interiores y se descarta un punto a < 0,5 m de otro ya
    aceptado de OTRA celda. Puntos repetidos dentro de la misma celda se dejan
    (son del anotador; ya generan la alerta de duplicados)."""
    if not points:
        return []
    lat0 = points[0]["lat"]
    order = sorted(range(len(points)), key=lambda i: (not points[i]["inner"],))
    kept, grid, r = [], {}, CROSS_CELL_DEDUP_M
    ms = _to_m([(p["lon"], p["lat"]) for p in points], lat0)
    for i in order:
        x, y = ms[i]; cx, cy = int(x // r), int(y // r); clash = False
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in grid.get((cx + dx, cy + dy), ()):
                    if points[j]["cell"] != points[i]["cell"] and math.hypot(x - ms[j][0], y - ms[j][1]) < r:
                        clash = True
        if not clash:
            kept.append(i); grid.setdefault((cx, cy), []).append(i)
    return [points[i] for i in sorted(kept)]
