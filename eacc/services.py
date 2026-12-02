"""EACC / KACC annual-report lookup.

A search matches, in this order: a certificate id ("EACC00123"), a parcel number (on any
form the report printed it), or -- when the term is a name rather than a parcel -- the
person / institution / case text the report names.
"""
import re

from litigation.services import _name_tokens
from ndungu.models import is_parcel_like, normalize_parcel_id, try_block_forms

from .models import EaccRecord


RECORDS = EaccRecord.objects

DISCLAIMER = (
    "This record is taken from published anti-corruption investigation and recovery records. "
    "It states what the authority reported -- an inquiry, a recovery suit, a preservation order -- "
    "and is not a finding that the land is encumbered or unlawfully held. The published report is "
    "the authoritative text."
)
MAX_MATCHES = 25
_ID = re.compile(r"^\s*eacc\d{5}\s*$", re.I)
_KEY = re.compile(r"^eacc:(\d+)$")


def is_eacc_key(term):
    return bool(_KEY.match((term or "").strip()))


def parcel_keys(*texts):
    keys = set()
    for text in texts:
        text = re.sub(r"\s+", " ", text or "").strip()
        k = normalize_parcel_id(text)
        if k:
            keys.add(k)
            keys.add(k.replace(",", ""))
        head = text.split(",")[0]            # "L.R. No. 24968/2, Karen" is also found by its number alone
        if "," in text and "/" in head:
            keys.add(normalize_parcel_id(head))
    return keys


def encode_keys(keys):
    return "|" + "|".join(sorted(keys)) + "|"


def _published_in(report_name):
    """The report's own title names the source, so what users see is the financial year only."""
    m = re.search(r"\d{4}/\d{4}", report_name or "")
    return f"Published record, FY {m.group(0)}" if m else "Published record"


def _payload(r, matched_on=""):
    return {
        "case_key": f"eacc:{r.pk}",
        "certificate_id": r.certificate_id,
        "parcel": r.parcel,
        "party": r.party,
        "institution": r.institution,
        "action": r.action,
        "action_type": r.action_type,
        "description": r.description,
        "report_pages": r.report_pages,
        "value_kes": r.value_kes,
        "source_table": r.source_table,
        "reference_type": r.reference_type,
        "notes": r.notes,
        "report_name": _published_in(r.report_name),
        "county": r.county,
        "matched_on": matched_on,
    }


def _result(rows, basis, matched_on=""):
    rows = list(rows)
    if not rows:
        return None
    return {
        "disclaimer": DISCLAIMER,
        "matches": [_payload(r, matched_on) for r in rows[:MAX_MATCHES]],
        "match_basis": basis,
        "total": len(rows),
        "truncated": len(rows) > MAX_MATCHES,
    }


@try_block_forms()
def find_eacc(raw_query):
    """EACC records matching this search term, as a payload dict, or None."""
    term = (raw_query or "").strip()
    if not term:
        return None
    key = _KEY.match(term)
    if key:
        return _result(RECORDS.filter(pk=key.group(1)), "record")
    if _ID.match(term):
        return _result(RECORDS.filter(certificate_id__iexact=term), "certificate")
    for k in parcel_keys(term):
        rows = list(RECORDS.filter(search_keys__contains=f"|{k}|"))
        if rows:
            return _result(rows, "parcel", term)
    if not is_parcel_like(term):
        tokens = _name_tokens(term)
        if tokens:
            qs = RECORDS.all()
            for t in tokens:
                qs = qs.filter(_text_q(t))
            return _result(qs, "name", term)
    return None


def _text_q(token):
    from django.db.models import Q
    return (Q(party__icontains=token) | Q(institution__icontains=token)
            | Q(description__icontains=token) | Q(parcel__icontains=token))


def list_item(m):
    """One line of the list shown when a name matches several records: who and what, so the
    user can tell which entry is theirs before opening it."""
    who = m["party"] or m["institution"] or "—"
    year = re.search(r"\d{4}/\d{4}", m["report_name"])
    context = " · ".join(x for x in (m["institution"] if m["party"] else "", m["action"], year.group(0) if year else "") if x)
    return {"parcel_id": m["case_key"], "display": f"{m['parcel']} — {who}"[:160], "context": context[:220]}


def eacc_index_stats():
    """What the certificate's 'indexed records' refers to: reports held, record count, refresh date."""
    from django.db.models import Count, Max
    from django.utils.timezone import localtime

    agg = EaccRecord.objects.aggregate(n=Count("id"), last=Max("imported_at"))
    reports = sorted(set(EaccRecord.objects.values_list("report_name", flat=True)))
    last = agg["last"]
    return {
        "count": agg["n"],
        "reports": reports,
        "as_of": f"{localtime(last):%d %b %Y}" if last else "",
    }


def nil_statement(searched):
    from ndungu.services import display_term, search_subject

    subject = search_subject(display_term(searched))
    target = f"parcel {searched}" if subject["kind"] == "property" else subject["ref"]
    return f"No anti-corruption record found against {target}."
