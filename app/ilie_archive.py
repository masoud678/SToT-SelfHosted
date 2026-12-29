"""Server-operator CLI: status and on-demand JSON export; no public endpoint."""
import argparse
import json
import sys
from types import SimpleNamespace
from . import research
from .config import settings
from .ilie_filters import predicate_for
from .ilie_record import now
from .ilie_insights import CATEGORY, export_record


def status():
    return {"program_enabled": settings.research_program_enabled,
            "collection_enabled": research.collection_active(),
            "key_configured": bool(settings.research_encryption_key),
            "ilie_categories_enabled": [c for c in settings.research_enabled_categories if c in ("ilie_video_record", "ilie_instagram_record", CATEGORY)],
            "storage": research.storage_stats(),
            "eligible_ilie_records": sum(1 for _ in research.iter_eligible_records(predicate=lambda r: r.get("category") in ("ilie_video_record", "ilie_instagram_record", CATEGORY)))}


def export(out, predicate):
    out.write('{"schema_version":"2.0","engine":"ILIE","exported_at":'+json.dumps(now())+',"records":[\n')
    n = 0
    for rec, _ in research.iter_eligible_records(predicate=predicate):
        if n: out.write(',\n')
        json.dump(export_record(rec), out, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        n += 1
    out.write('\n],"record_count":'+str(n)+'}\n')
    return n


def main():
    p=argparse.ArgumentParser(); sub=p.add_subparsers(dest="cmd",required=True)
    sub.add_parser("status")
    e=sub.add_parser("export"); e.add_argument("--date-from",default=""); e.add_argument("--date-to",default=""); e.add_argument("--language",default=""); e.add_argument("--topic",default=""); e.add_argument("--min-views",type=int)
    a=p.parse_args()
    if a.cmd=="status": print(json.dumps(status(),indent=2)); return
    a.ilie_only=True
    if not settings.research_encryption_key: raise SystemExit("Research key not configured; no export generated.")
    export(sys.stdout,predicate_for(a))

if __name__=="__main__": main()
