"""Load the Kenya Gazette notice CSVs (data/gazette/*.csv) into GazetteNotice.

One CSV per Gazette issue (see OpenLawProject/gazette_notices). Re-runnable: each
file's rows replace that file's previous rows, so a corrected CSV is picked up and
an issue is never loaded twice. Files ending in _review.csv are ignored.

Usage:
    python manage.py import_gazette
"""
import csv
import re
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from gazette.models import GazetteNotice
from gazette.services import encode_keys, parcel_keys


def _clean(v):
    v = (v or "").strip()
    return "" if v in ("—", "-") else v


def _int(v):
    m = re.match(r"\d+", (v or "").strip())
    return int(m.group(0)) if m else None


class Command(BaseCommand):
    help = "Import Kenya Gazette notice CSVs from data/gazette/."

    def handle(self, *args, **options):
        folder = Path(settings.BASE_DIR) / "data" / "gazette"
        files = sorted(p for p in folder.glob("*.csv") if not p.stem.endswith("_review"))
        if not files:
            self.stderr.write(f"No CSV files in {folder}")
            return
        total = 0
        for path in files:
            with open(path, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            objs = []
            for r in rows:
                parcel = _clean(r.get("Parcel"))
                if not parcel:
                    continue
                notice_no = _clean(r.get("Gazette Notice No. (Year)"))
                m = re.match(r"(\d+)\s+of\s+(\d{4})", notice_no)
                objs.append(GazetteNotice(
                    parcel=parcel[:500],
                    search_keys=encode_keys(parcel_keys(parcel)),
                    proprietor=_clean(r.get("Proprietor / Applicant")),
                    particulars=_clean(r.get("Particulars (ID / Address)")),
                    description=_clean(r.get("Property Description")),
                    nature=_clean(r.get("Nature of Notice")),
                    court_order=(r.get("Court Order Involved? (Yes/No)") or "").strip().lower() == "yes",
                    court_ref=_clean(r.get("Court & Case Reference")),
                    officer=_clean(r.get("Issuing Officer & Office"))[:300],
                    location=_clean(r.get("Property Location"))[:300],
                    notice_date=_clean(r.get("Notice Date"))[:100],
                    issue=_clean(r.get("Gazette Volume & Issue"))[:60],
                    notice_no=notice_no[:40],
                    notice_number=int(m.group(1)) if m else 0,
                    notice_year=int(m.group(2)) if m else 0,
                    pages=_clean(r.get("Page(s) in Issue"))[:30],
                    printed_pages=_clean(r.get("Printed Gazette Page(s)"))[:30],
                    county=_clean(r.get("County"))[:100],
                    place=_clean(r.get("Place"))[:100],
                    category=_clean(r.get("Notice Category"))[:100],
                    objection_days=_int(r.get("Objection Period (days)")),
                    area=_clean(r.get("Area (as printed)"))[:100],
                    revokes=_clean(r.get("Revokes Gazette Notice"))[:100],
                    office_ref=_clean(r.get("Gazette Office Ref."))[:40],
                    source_file=path.name[:200],
                ))
            with transaction.atomic():
                GazetteNotice.objects.filter(source_file=path.name).delete()
                GazetteNotice.objects.bulk_create(objs, batch_size=500)
            total += len(objs)
            self.stdout.write(f"{path.name}: {len(objs)} notices")
        # a CSV removed from the folder is removed from the index too
        gone, _ = GazetteNotice.objects.exclude(source_file__in=[p.name for p in files]).delete()
        self.stdout.write(self.style.SUCCESS(
            f"Gazette import: {total} rows from {len(files)} issue file(s), {gone} removed, "
            f"{GazetteNotice.objects.count()} notices indexed."))
