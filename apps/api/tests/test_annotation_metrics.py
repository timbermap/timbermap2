"""Pruebas de annotation_metrics (puro Python):  cd apps/api && python3 -m pytest -q tests/test_annotation_metrics.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import annotation_metrics as M

LAT = -32.4
M_LON = 1 / (111320 * 0.8443)   # grados de lon por metro a -32.4°
M_LAT = 1 / 110540


def p(x_m, y_m):
    return (-57.6 + x_m * M_LON, LAT + y_m * M_LAT)


def test_emparejamiento_cruza_el_borde():
    # celda x∈[0,25] m. Copa del modelo ADENTRO a 0,3 m del borde; el anotador
    # la marcó 0,5 m más allá, en la banda (afuera) → acierto, no FP+FN.
    prod_in = [p(24.7, 10), p(10, 10)]
    ann_in = [p(10, 10.2)]
    ann_band = [p(25.2, 10)]
    m = M.cell_metrics_band(prod_in, [], ann_in, ann_band, n_ann_total=2)
    assert m["n_prod"] == 2 and m["n_ann"] == 1 and m["n_ann_band"] == 1
    assert m["tp_prod"] == 2 and m["precision"] == 1.0      # las 2 del modelo confirmadas
    assert m["tp_ann"] == 1 and m["recall"] == 1.0          # la anotada de adentro estaba
    # sin banda, la del borde sería un falso positivo del modelo
    assert M.cell_metrics(prod_in, ann_in)["precision"] == 0.5


def test_solo_cuentan_los_de_adentro():
    # copa del modelo en la banda sin anotar: no penaliza a ESTA celda
    m = M.cell_metrics_band([p(10, 10)], [p(25.6, 3)], [p(10, 10)], [], n_ann_total=1)
    assert m["precision"] == 1.0 and m["recall"] == 1.0 and m["fp"] == 0


def test_dedupe_entre_celdas_queda_la_interior():
    pts = [
        {"lon": p(25.2, 5)[0], "lat": p(25.2, 5)[1], "cell": "A", "inner": False},   # banda de A
        {"lon": p(25.4, 5)[0], "lat": p(25.4, 5)[1], "cell": "B", "inner": True},    # interior de B, a 0,2 m
        {"lon": p(10, 5)[0], "lat": p(10, 5)[1], "cell": "A", "inner": True},
        {"lon": p(10.2, 5)[0], "lat": p(10.2, 5)[1], "cell": "A", "inner": True},    # duplicado de la MISMA celda: se queda
        {"lon": p(25.1, 20)[0], "lat": p(25.1, 20)[1], "cell": "A", "inner": False}, # banda sin vecina: se queda
    ]
    kept = M.dedupe_cross_cells(pts)
    cells = [(k["cell"], k["inner"]) for k in kept]
    assert ("A", False) in cells and len(kept) == 4
    assert not any(k["cell"] == "A" and not k["inner"] and abs(k["lat"] - p(0, 5)[1]) < 1e-9 for k in kept)


def test_distancia_de_emparejamiento_unica():
    # MATCH_DIST_M = 1,0 m: a 0,9 m empareja, a 1,2 m ya no (con 1,5 m sí emparejaba)
    assert M.MATCH_DIST_M == 1.0 and M.MATCH_M == M.MATCH_DIST_M
    assert M.cell_metrics_band([p(10, 10)], [], [p(10.9, 10)], [], 1)["tp"] == 1
    m = M.cell_metrics_band([p(10, 10)], [], [p(11.2, 10)], [], 1)
    assert m["tp"] == 0 and m["match_m"] == 1.0
    assert M.match([p(10, 10)], [p(11.2, 10)], r=1.5) == 1


def test_metricas_viejas_se_marcan_para_recalcular():
    assert M.metrics_stale({"match_m": 1.5}) and M.metrics_stale({"tp": 1})
    assert not M.metrics_stale({"match_m": M.MATCH_DIST_M}) and not M.metrics_stale(None)
