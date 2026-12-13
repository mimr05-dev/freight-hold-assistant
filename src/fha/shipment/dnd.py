"""
This is where demurrage and detention are worked out, in code (POL-01 2.4: never estimated by hand or by an assistant).

Rules used (TAR-01 v3 and POL-01 v2):
1. import free time is combined D&D and starts on the day of discharge (TAR-01 1.2)
   days in port = empty return date - discharge date, chargeable days = days in port - free days
2. export detention starts when the empty container is picked up (TAR-01 1.3): gate-in - gate-out - free days
3. rolled export boxes pay port storage after 4 free days, RM30 (20ft) or RM60 (40ft) a day (TAR-01 4.1)
4. tiers are applied in order, per container (TAR-01 3.1)
5. days caused by a hold = the smaller of the chargeable days and the days of the hold (POL-01 2.2)
6. amount for a cause = total amount x days caused / chargeable days (POL-01 2.3)
"""
import csv
from datetime import date
from functools import lru_cache

from ..config import get_settings
from . import causes as C

#CONSTANT CONFIG
STORAGE_FREE_DAYS = 4
STORAGE_RATE = {"20": 30, "40": 60}


@lru_cache(maxsize=1)
def tariff():
    path = get_settings().exports_dir / "REF_carrier_free_time_and_tariff.csv"
    out = {}
    with path.open(encoding="utf-8") as file:
        for r in csv.DictReader(file):
            if not r.get("carrier_code") or not r.get("tier_days"):
                continue
            t = out.setdefault(r["carrier_code"], {"carrier": r["carrier"], "import_free": int(r["import_combined_free_days"]),
                                                    "export_free": int(r["export_empty_detention_free_days"]),
                                                    "tiers": [], "valid_from": r["valid_from"]})
            t["tiers"].append({"days": None if r["tier_days"] == "thereafter" else int(r["tier_days"]),
                               "20": float(r["rate_20ft_RM_per_day"]), "40": float(r["rate_40ft_RM_per_day"])})
    return out


# ---------- helpers ----------
def _d(s):
    return date.fromisoformat(s) if s else None


def tiered(days:int, size:str, tiers:list):
    """Applies the tiers in order and returns the amount with a line per tier."""
    left, amount, lines = days, 0.0, []
    for tier in tiers:
        if left <= 0:
            break
        n = left if tier["days"] is None else min(left, tier["days"])
        rate = tier[size]
        lines.append({"days": n, "rate": rate, "amount": n * rate})
        amount += n * rate
        left -= n
    return amount, lines


def container_charge(direction:str, carrier:str, cntr:dict, today:str):
    t = tariff().get(carrier)
    size = "40" if str(cntr["size"]).startswith("4") else "20"
    if not t:
        return {"container": cntr["cntr_no"], "error": f"no tariff for carrier {carrier}"}
    if direction == "IMPORT":
        start, end = _d(cntr["discharge"]), _d(cntr["empty_return"])
        free = t["import_free"]
        basis = "discharge to empty return"
    else:
        start, end = _d(cntr["gate_out"]), _d(cntr["gate_in"])
        free = t["export_free"]
        basis = "empty pick-up to full gate-in"
    if not start:
        return {"container": cntr["cntr_no"], "size": size, "status": "not started", "chargeable_days": 0, "amount": 0.0,
                "note": "the free-time clock has not started (no discharge / pick-up date yet)"}
    running = end is None
    end = end or _d(today)
    days_used = (end - start).days
    chargeable = max(0, days_used - free)
    amount, lines = tiered(chargeable, size, t["tiers"])
    return {"container": cntr["cntr_no"], "size": size, "basis": basis, "start": start.isoformat(), "end": end.isoformat(),
            "running": running, "days_used": days_used, "free_days": free, "chargeable_days": chargeable,
            "amount": round(amount, 2), "tiers": lines, "free_time_ends": date.fromordinal(start.toordinal() + free).isoformat()}


def storage_charge(cntr:dict, sail_date:str | None):
    # Port storage for rolled export boxes: gate-in to the sailing actually taken, after 4 free days.
    if not cntr.get("gate_in") or not sail_date:
        return None
    days = (_d(sail_date) - _d(cntr["gate_in"])).days
    over = max(0, days - STORAGE_FREE_DAYS)
    size = "40" if str(cntr["size"]).startswith("4") else "20"
    return {"container": cntr["cntr_no"], "days_in_port": days, "storage_days": over, "rate": STORAGE_RATE[size],
            "amount": float(over * STORAGE_RATE[size])}


def split_by_cause(chargeable:int, total:float, holds:list[dict]):
    """POL-01: each hold takes min(remaining chargeable days, hold days), in the order the holds started."""
    out, left = [], chargeable
    for h in sorted(holds, key=lambda h: h["start"] or ""):
        if left <= 0 or h["cause"] in C.NO_DND:
            continue
        days = min(left, max(0, h["days"]))
        if days <= 0:
            continue
        out.append({"cause": h["cause"], "label": C.label(h["cause"]), "paid_by": C.paid_by(h["cause"]),
                    "party": C.party(h["cause"]), "hold_days": h["days"], "days": days,
                    "amount": round(total * days / chargeable, 2) if chargeable else 0.0,
                    "window": [h["start"], h["end"]], "evidence": h.get("evidence", [])})
        left -= days
    if left > 0 and chargeable:
        out.append({"cause": None, "label": "Not explained by the evidence on file", "paid_by": "To be decided by a supervisor",
                    "party": "unknown", "hold_days": None, "days": left, "amount": round(total * left / chargeable, 2),
                    "window": None, "evidence": []})
    return out


def compute(job:dict, cntrs:list[dict], holds:list[dict], today:str, sail_date:str | None = None):
    per = [container_charge(job["direction"], job["carrier"], container, today) for container in cntrs]
    per_ok = [p for p in per if "chargeable_days" in p]
    total = round(sum(box["amount"] for box in per_ok), 2)
    chargeable = max([box["chargeable_days"] for box in per_ok], default=0)
    split = split_by_cause(chargeable, total, holds) if total > 0 else []
    storage = [s for s in (storage_charge(container, sail_date) for container in cntrs) if s] if job["direction"] == "EXPORT" else []
    t = tariff().get(job["carrier"], {})
    return {"carrier": t.get("carrier"), "tariff": "TAR-01 v3 (2026) / REF_carrier_free_time_and_tariff.csv",
            "free_days": t.get("import_free" if job["direction"] == "IMPORT" else "export_free"),
            "containers": per, "chargeable_days": chargeable, "total": total,
            "running": any(box.get("running") for box in per_ok), "split": split, "storage": storage,
            "storage_total": round(sum(s["amount"] for s in storage), 2)}
