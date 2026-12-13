r"""
This compares two local OCR engines on the scanned documents, using two ingested data folders.
Usage:  python scripts\ocr_compare.py DATA_DIR_ENGINE_A DATA_DIR_ENGINE_B
For each it prints scanned documents, readable share, linked to a job, mean OCR confidence, ID cards detected
and real mismatches found. No document text is printed.
"""
import sqlite3
import sys


def stats(path):
    c = sqlite3.connect(f"{path}/app.sqlite")
    q = lambda sql: c.execute(sql).fetchone()[0]
    scans = "method LIKE 'ocr:%'"
    return {"engine": q(f"SELECT method FROM documents WHERE {scans} LIMIT 1"),
            "scanned docs": q(f"SELECT COUNT(*) FROM documents WHERE {scans}"),
            "readable": q(f"SELECT SUM(readable) FROM documents WHERE {scans}"),
            "linked to a job": q(f"SELECT COUNT(*) FROM documents WHERE {scans} AND job_no IS NOT NULL"),
            "mean confidence": round(q(f"SELECT AVG(ocr_quality) FROM documents WHERE {scans}"), 1),
            "rotated pages fixed": q(f"SELECT SUM(rotated) FROM documents WHERE {scans}"),
            "ID cards detected": q("SELECT COUNT(*) FROM documents WHERE doc_type='IDCARD'"),
            "real mismatches": q("SELECT COUNT(*) FROM mismatches WHERE severity='real'"),
            "events": q("SELECT COUNT(*) FROM events")}


if __name__ == "__main__":
    a, b = stats(sys.argv[1]), stats(sys.argv[2])
    print(f"| Measure | {a['engine']} | {b['engine']} |\n| --- | --- | --- |")
    for k in a:
        if k != "engine":
            print(f"| {k} | {a[k]} | {b[k]} |")
