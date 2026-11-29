"""Convierte la planilla de ventas (VTAS S_IVA) en el JSON que usa el tablero.

Por cada mes toma:
  - "DB <MES>": detalle de ventas (A Tienda, B Fecha, G Comprobante, K Descripción,
    L Cantidad, O Monto de ventas).
  - "<MES>": hoja resumen; de las filas "TOTAL - <CANAL>" lee FCT ($) (col. E)
    y FCT (U) (col. H), y Budget ($) / Budget (U) si hay columnas con ese encabezado
    (BUDGET, BGT, PPTO o PRESUPUESTO; con "(U)" o "UNID" = unidades).
Las hojas resumen sin "DB <MES>" (meses futuros) igual se leen como plan del año fiscal.
"""
import calendar
import datetime as dt
from collections import defaultdict

from openpyxl import load_workbook

CANALES = ["RETIRO", "BARILOCHE", "E-COMMERCE", "MAYORISTA"]  # siempre presentes
NO_CANAL = {"RETAIL", "TOTALES", "TOTAL"}  # filas de subtotal de la hoja resumen
MESES = {"ENE": 1, "FEB": 2, "MAR": 3, "ABR": 4, "MAY": 5, "JUN": 6, "JUL": 7,
         "AGO": 8, "SEP": 9, "SEPT": 9, "OCT": 10, "NOV": 11, "DIC": 12}
FY_START = 5  # el año fiscal arranca en mayo (FY27 = may 2026 - abr 2027)
NOMBRES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio",
           "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]


def _num(v):
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return 0.0


def _find_fct_cols(rows):
    """Ubica las columnas de FCT ($) y FCT (U) por su encabezado (el formato cambia entre meses)."""
    for r in rows[:12]:
        heads = [str(v).strip().upper() if v is not None else "" for v in r]
        money = next((i for i, h in enumerate(heads) if h in ("FCT ($)", "FCT VENTA", "FCT VENTAS", "FCT (ARS)")), None)
        units = next((i for i, h in enumerate(heads) if h in ("FCT (U)", "FCT UNIDADES")), None)
        if money is not None and units is not None:
            return money, units
    return 4, 7  # columnas E y H (formato de NOV)


def _is_bud(h):
    return h.startswith(("BUDGET", "BGT", "PPTO", "PRESUP"))


def _is_units(h):
    return "(U)" in h or "UNID" in h


def _find_bud_cols(rows):
    """Ubica las columnas de Budget ($) y Budget (U) por su encabezado. Si no hay, devuelve None."""
    for r in rows[:12]:
        heads = [str(v).strip().upper() if v is not None else "" for v in r]
        money = next((i for i, h in enumerate(heads) if _is_bud(h) and not _is_units(h)), None)
        units = next((i for i, h in enumerate(heads) if _is_bud(h) and _is_units(h)), None)
        if money is not None or units is not None:
            return money, units
    return None, None


def _read_fct(ws):
    rows = [r for r in ws.iter_rows(min_row=1, max_row=1000, max_col=30, values_only=True)]
    cm, cu = _find_fct_cols(rows)
    bm, bu = _find_bud_cols(rows)
    cell = lambda r, i: _num(r[i]) if i is not None and len(r) > i else 0.0
    fct = {}
    for r in rows:
        label = next((v for v in r[:3] if isinstance(v, str) and v.strip().upper().startswith("TOTAL - ")), None)
        if label and len(r) > max(cm, cu):
            fct[label.strip()[8:].strip().upper()] = {"fct": _num(r[cm]), "fctU": _num(r[cu]),
                                                      "bud": cell(r, bm), "budU": cell(r, bu)}
    return fct


def _read_month(ws_db, ws_sum, code):
    day = defaultdict(lambda: [0.0, 0, set()])
    lin = defaultdict(lambda: [0.0, 0])
    year = None
    month = MESES[code]
    for r in ws_db.iter_rows(min_row=2, max_col=15, values_only=True):
        if len(r) < 15:
            continue
        tienda, fecha = r[0], r[1]
        if not tienda or not isinstance(fecha, (dt.datetime, dt.date)):
            continue
        tienda = str(tienda).strip().upper()
        if tienda in NO_CANAL or fecha.month != month:
            continue
        year = year or fecha.year
        k = (tienda, fecha.day)
        monto, cant = _num(r[14]), int(_num(r[11]))
        day[k][0] += monto
        day[k][1] += cant
        if r[6]:
            day[k][2].add(str(r[6]).strip())
        lk = (tienda, str(r[10] or "Sin línea").strip())
        lin[lk][0] += monto
        lin[lk][1] += cant
    if year is None:
        return None
    days = calendar.monthrange(year, month)[1]
    fct = _read_fct(ws_sum) if ws_sum is not None else {}
    # Canales fijos + cualquier tienda extra que aparezca en el detalle o en la hoja (ej. POP UP)
    extras = sorted(({k[0] for k in day} | set(fct)) - set(CANALES) - NO_CANAL)
    canales = {}
    for c in CANALES + extras:
        canales[c] = {
            "fct": fct.get(c, {}).get("fct", 0),
            "fctU": fct.get(c, {}).get("fctU", 0),
            "bud": fct.get(c, {}).get("bud", 0),
            "budU": fct.get(c, {}).get("budU", 0),
            "diario": [[round(day[(c, d)][0], 2), day[(c, d)][1], len(day[(c, d)][2])]
                       for d in range(1, days + 1)],
            "lineas": sorted([[k[1], round(v[0], 2), v[1]] for k, v in lin.items() if k[0] == c],
                             key=lambda x: -x[1]),
        }
    return {"mes": f"{NOMBRES[month]} {year}", "year": year, "month": month, "days": days,
            "fuente": f"{ws_db.title.strip()} / {code}", "canales": canales}


def build_payload(path, filename):
    """Procesa la planilla. Cada mes guarda de qué archivo salió para poder combinar cargas."""
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        names = {n.strip().upper(): n for n in wb.sheetnames}
        meses, codes_sum = {}, []
        for key, real in names.items():
            if key in MESES:
                codes_sum.append(key)
            parts = key.split()
            if len(parts) != 2 or parts[0] != "DB" or parts[1] not in MESES:
                continue
            code = parts[1]
            ws_sum = wb[names[code]] if code in names else None
            m = _read_month(wb[real], ws_sum, code)
            if m:
                m["archivo"] = filename
                m["actualizado"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
                meses[f"{m['year']}-{m['month']:02d}"] = m
        if not meses:
            raise ValueError("No encontré pestañas 'DB <MES>' con ventas (por ejemplo 'DB NOV').")
        # Plan del año fiscal (FCT y Budget de cada hoja resumen, tenga ventas o no).
        # El año de una hoja sin ventas se deduce del año fiscal del último mes con ventas.
        last = meses[max(meses)]
        fy = last["year"] if last["month"] >= FY_START else last["year"] - 1
        con_venta = {m["month"]: m["year"] for m in meses.values()}
        plan = {}
        for code in codes_sum:
            month = MESES[code]
            year = con_venta.get(month, fy if month >= FY_START else fy + 1)
            canales = {c: v for c, v in _read_fct(wb[names[code]]).items() if c not in NO_CANAL}
            if canales:
                plan[f"{year}-{month:02d}"] = canales
    finally:
        wb.close()
    return {"archivo": filename,
            "actualizado": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "meses": dict(sorted(meses.items())), "plan": dict(sorted(plan.items()))}
