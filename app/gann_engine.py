"""Price/time cycle context for SAS PRO; outputs are reference zones, not signals."""
from __future__ import annotations
from datetime import date, datetime, timedelta
import math

TIME_CYCLES = (30, 45, 60, 90, 120, 144, 180, 270, 360)
SQUARE_STEPS = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0)

def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or "")[:10])
    except (TypeError, ValueError):
        return None

def analyze_gann(candles):
    rows = []
    for item in candles or []:
        try:
            stamp = _date(item.get("date") or item.get("datetime"))
            high, low, close = float(item["high"]), float(item["low"]), float(item["close"])
            if stamp and high >= low > 0 and close > 0:
                rows.append({"date": stamp, "high": high, "low": low, "close": close})
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    rows.sort(key=lambda x: x["date"])
    if len(rows) < 45:
        return {"status": "insufficient_data", "message": "يلزم 45 شمعة يومية صالحة على الأقل."}
    pivots = []
    for i in range(2, len(rows)-2):
        if all(rows[i]["high"] >= rows[j]["high"] for j in range(i-2,i+3) if j != i):
            pivots.append((i, rows[i]["high"], "قمة"))
        if all(rows[i]["low"] <= rows[j]["low"] for j in range(i-2,i+3) if j != i):
            pivots.append((i, rows[i]["low"], "قاع"))
    if not pivots:
        return {"status": "insufficient_data", "message": "لم يتم العثور على قمة أو قاع مؤكد."}
    idx, anchor_price, anchor_type = max(pivots, key=lambda x:x[0])
    anchor_date, last = rows[idx]["date"], rows[-1]
    elapsed = (last["date"] - anchor_date).days
    windows = [{"cycle_days": n, "date": (anchor_date+timedelta(days=n)).isoformat(),
                "days_from_latest": (anchor_date+timedelta(days=n)-last["date"]).days}
               for n in TIME_CYCLES if n > elapsed][:6]
    root = math.sqrt(anchor_price)
    levels = sorted({round((root + direction*step)**2, 4)
                     for step in SQUARE_STEPS for direction in (-1,1)
                     if root + direction*step > 0
                     and abs((root+direction*step)**2-last["close"])/last["close"] <= .75})
    delta = last["close"]-anchor_price
    fan = [{"ratio": f"{ratio:g}:1", "reference_price": round(anchor_price+delta*ratio,4)}
           for ratio in (.25,.5,1,2,4) if anchor_price+delta*ratio > 0]
    return {"status":"ok","as_of":last["date"].isoformat(),
            "anchor":{"type":anchor_type,"date":anchor_date.isoformat(),"price":round(anchor_price,4)},
            "elapsed_calendar_days":elapsed,"time_windows":windows,
            "square_levels":levels,"fan_references":fan,
            "method_notes":["نوافذ زمنية احتمالية وليست مواعيد انعكاس مؤكدة.",
             "المستويات الهندسية مرجعية وليست دعماً أو مقاومة مؤكدة دون توافق مع بنية السعر.",
             "مراجع الزوايا تقريبية وتحتاج ضبط مقياس السعر والزمن على الشارت."]}
