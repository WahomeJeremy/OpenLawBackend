"""Kenya Gazette notice lookup.

A search matches, in this order: a gazette notice number ("notice 17572",
"17572 of 2026"), a parcel number (exact, on any of the forms the notice printed:
"L.R. No. 12507/52 (Original No. 12507/34/11)" is found by either number), or --
when the term is a name rather than a parcel -- the proprietor / applicant.
"""
import re

from django.utils import timezone

from litigation.services import _name_tokens
from ndungu.models import is_parcel_like, normalize_parcel_id, try_block_forms

from .models import GazetteNotice

DISCLAIMER = (
    "This record is taken from a land-related notice published in the Kenya Gazette. "
    "It is reference information only -- a published notice is not, by itself, a finding "
    "of encumbrance. The printed Gazette is the authoritative text."
)
MAX_MATCHES = 25

_KEY = re.compile(r"^gazette-notice:(\d+)$")
_NOTICE_NO = re.compile(
    r"^\s*(?:(?:gazette\s+)?notice\s*(?:no\.?)?\s*(\d{1,6})(?:\s+of\s+(\d{4}))?"
    r"|(\d{1,6})\s+of\s+(\d{4}))\s*$", re.I)
_LEAD = re.compile(r"^(?:plot|portion|parcel)\s+(?:l\.?\s*r\.?\s*)?no\.?\s*", re.I)
# A bracketed number in a parcel ("(Original No. 12507/34/11)", "(Nairobi/Block 19/62)") is
# another number for the same parcel. Brackets with no digits ("(Kirobon)") are just names.
_PAREN_NUM = re.compile(r"\(\s*([^()]*\d[^()]*?)\s*\)")
_LABEL = re.compile(r"^(?:original|formerly|former)\s*(?:no\.?)?\s*", re.I)


def is_gazette_key(term):
    return bool(_KEY.match((term or "").strip()))


def parcel_keys(text):
    """Every normalised form under which a parcel could be searched."""
    text = re.sub(r"\s+", " ", text or "").strip()
    without = _PAREN_NUM.sub("", text).strip()
    forms = {text, without, _LEAD.sub("", text), _LEAD.sub("", without)}
    for alt in _PAREN_NUM.findall(text):
        forms.add(_LABEL.sub("", alt.strip()))
    keys = set()
    for f in forms:
        k = normalize_parcel_id(f)
        if k:
            keys.add(k)
            keys.add(k.replace(",", ""))
    # "L.R. No. 28867/1, Parcel No. L3-47" is also found by its L.R. number alone
    head = text.split(",")[0]
    if "," in text and "/" in head:
        k = normalize_parcel_id(_LEAD.sub("", head))
        if k:
            keys.add(k)
    # "Portion No. 4018, Malindi, Lt. 38, ..." -> "PORTION 4018 MALINDI"
    m = re.match(r"^(?:portion|plot)\s+no\.?\s*(\d+)\s*,\s*([A-Za-z ]+?)\s*(?:,|$)", text, re.I)
    if m:
        keys.add(f"PORTION {m.group(1)} {m.group(2).upper()}")
        keys.add(f"PORTION NO {m.group(1)} {m.group(2).upper()}")
    return keys


def encode_keys(keys):
    return "|" + "|".join(sorted(keys)) + "|"


def _payload(n, matched_on=""):
    return {
        "case_key": f"gazette-notice:{n.pk}",
        "parcel": n.parcel,
        "proprietor": n.proprietor,
        "particulars": n.particulars,
        "description": n.description,
        "nature": n.nature,
        "court_order": n.court_order,
        "court_ref": n.court_ref,
        "officer": n.officer,
        "location": n.location,
        "notice_date": n.notice_date,
        "issue": n.issue,
        "notice_no": n.notice_no,
        "pages": n.pages,
        "printed_pages": n.printed_pages,
        "county": n.county,
        "place": n.place,
        "category": n.category,
        "objection_days": n.objection_days,
        "area": n.area,
        "revokes": n.revokes,
        "office_ref": n.office_ref,
        "matched_on": matched_on,
    }


def _result(rows, basis, matched_on=""):
    rows = list(rows)
    if not rows:
        return None
    return {
        "disclaimer": DISCLAIMER,
        "matches": [_payload(n, matched_on) for n in rows[:MAX_MATCHES]],
        "match_basis": basis,
        "total": len(rows),
        "truncated": len(rows) > MAX_MATCHES,
    }


@try_block_forms()
def find_gazette(raw_query):
    """Notices matching this search term, as a payload dict, or None."""
    term = (raw_query or "").strip()
    if not term:
        return None

    key = _KEY.match(term)
    if key:
        return _result(GazetteNotice.objects.filter(pk=key.group(1)), "notice")

    m = _NOTICE_NO.match(term)
    if m:
        number = int(m.group(1) or m.group(3))
        year = m.group(2) or m.group(4)
        qs = GazetteNotice.objects.filter(notice_number=number)
        if year:
            qs = qs.filter(notice_year=int(year))
        return _result(qs, "notice", f"Gazette Notice No. {number}")

    keys = parcel_keys(term)
    rows = []
    for k in keys:
        rows = list(GazetteNotice.objects.filter(search_keys__contains=f"|{k}|"))
        if rows:
            return _result(rows, "parcel", term)

    if not is_parcel_like(term):
        tokens = _name_tokens(term)
        if tokens:
            qs = GazetteNotice.objects.all()
            for t in tokens:
                qs = qs.filter(proprietor__icontains=t)
            return _result(qs, "proprietor", term)
    return None


def list_item(n):
    """One line of the list shown when a name matches several notices."""
    context = " · ".join(x for x in (f"Notice {n['notice_no']}", n["issue"], n["notice_date"]) if x)
    return {"parcel_id": n["case_key"], "display": f"{n['parcel']} — {n['proprietor']}"[:160], "context": context}


def gazette_index_stats():
    """What the certificate's 'indexed notices' refers to: which Gazette issues are
    held, how many notices, and when the index was last refreshed."""
    from django.db.models import Count, Max
    from django.utils.timezone import localtime

    agg = GazetteNotice.objects.aggregate(n=Count("id"), last=Max("imported_at"))
    issues = sorted(set(GazetteNotice.objects.values_list("issue", flat=True)))
    last = agg["last"]
    return {
        "count": agg["n"],
        "issues": issues,
        "issues_display": ", ".join(i.replace("Vol. ", "Vol. ").replace("—", " ") for i in issues),
        "as_of": f"{localtime(last):%d %b %Y}" if last else "",
    }


def nil_statement(searched):
    from ndungu.services import display_term, search_subject

    subject = search_subject(display_term(searched))
    target = f"parcel {searched}" if subject["kind"] == "property" else subject["ref"]
    return f"No Kenya Gazette notice recorded against {target}."
