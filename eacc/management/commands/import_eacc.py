"""Load the EACC certificates table (data/eacc/eacc_certificates.csv) into EaccRecord.

The CSV is built by OpenLawProject/gazette_notices/build_eacc_certificates.py. Re-runnable:
the whole table is replaced, so a corrected CSV is picked up and nothing is loaded twice.

Usage:
    python manage.py import_eacc
"""
import csv
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from eacc.models import EaccRecord
from eacc.services import encode_keys, parcel_keys


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


class Command(BaseCommand):
    help = "Import EACC certificate rows from data/eacc/eacc_certificates.csv."

    def handle(self, *args, **options):
        path = Path(settings.BASE_DIR) / "data" / "eacc" / "eacc_certificates.csv"
        if not path.exists():
            self.stderr.write(f"Missing {path}")
            return
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        objs = []
        for r in rows:
            g = lambda c: (r.get(c) or "").strip()
            ref = g("Parcel Ref (derived)")
            keys = parcel_keys(ref, g("Parcel Key (derived)")) if ref else set()
            objs.append(EaccRecord(
                certificate_id=g("Certificate ID"),
                parcel=g("Parcel/Plot/Land No")[:500],
                search_keys=encode_keys(keys) if keys else "",
                party=g("Preserved from/Allocated to/Recovered from"),
                institution=g("Related/Institution/Recovered for"),
                action=g("Action taken"),
                description=g("Description/Case Number/Case Summary"),
                report_pages=g("At Pages in report")[:60],
                value_kes=g("Value (KES)")[:60],
                source_table=g("Source in Report")[:200],
                reference_type=g("Reference Type")[:60],
                notes=g("Notes"),
                report_name=g("Report Name")[:200],
                parcel_ref=ref[:500],
                county=g("County (derived)")[:100],
                action_type=g("Action Type (derived)")[:60],
                report_year_end=_int(g("Report Year End (derived)")),
            ))
        with transaction.atomic():
            EaccRecord.objects.all().delete()
            EaccRecord.objects.bulk_create(objs, batch_size=500)
        self.stdout.write(self.style.SUCCESS(f"Imported {len(objs)} EACC records."))
