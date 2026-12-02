"""Ndung'u Report API (PRD section 4).

GET  /api/ndungu/search/?q=...      -> structured certificate JSON + ledger token
GET  /api/ndungu/verify/<ref>/      -> resolve a reference against the audit ledger
"""
from django.conf import settings
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import HttpResponse
from django.urls import reverse
from rest_framework import status as http_status
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from conversions.services import find_conversions
from eacc.services import find_eacc, is_eacc_key, list_item as eacc_list_item
from gazette.services import find_gazette, is_gazette_key, list_item as gazette_list_item
from litigation.services import (
    active_review,
    case_list_item,
    find_litigation,
    is_case_key,
    review_payload,
)

from .models import CertificateLog, Parcel, normalize_parcel_id
from .services import (
    _parcels_by_alternate_id,
    build_combined_certificate,
    clean_source,
    conversion_numbers,
    display_term,
    log_search,
    now_eat,
    pdf_filename,
    render_certificate_pdf,
    resolve_via_conversion,
    run_search,
    source_status,
    suggestion_payload,
    verify_url,
)


def _metadata(request, searched_id, reference):
    dt = now_eat()
    return {
        "searched_parcel_id": searched_id,
        "timestamp": dt.isoformat(),                  # machine-readable (JSON/API)
        "generated_display": f"{dt:%d %b %Y, %H:%M} EAT",  # human-readable (PDF)
        "certificate_reference": reference,
        "verify_url": verify_url(reference),          # public verify page (QR target)
        "verification_link": request.build_absolute_uri(
            reverse("ndungu:verify", args=[reference])
        ),
    }


def _litigation_by_other_number(conversion_info):
    for num in conversion_numbers(conversion_info):
        info = find_litigation(num)
        if info:
            return info
    return None


def _eacc_by_other_number(conversion_info):
    """The same parcel under its other LR number (old <-> new): an EACC report names the
    number that was current when it was written."""
    for num in conversion_numbers(conversion_info):
        info = find_eacc(num)
        if info:
            return info
    return None


def _gazette_by_other_number(conversion_info):
    for num in conversion_numbers(conversion_info):
        info = find_gazette(num)
        if info:
            return info
    return None


def _picked_parcel(parcels, pick):
    """The Ndung'u record the user chose from the possible matches -- only ever one of the
    records actually offered for this search, so 'selected from possible matches' is true."""
    pick = (pick or "").strip()
    if not pick:
        return None
    key = normalize_parcel_id(pick)
    for p in parcels:
        if p.parcel_id_clean == pick or p.normalized_lr == key:
            return p
    return None


def _merge_info(a, b, key):
    """Two lookups of the same dataset (the typed term, and the chosen parcel) as one, with
    each case / notice once. The typed term's basis and caution stay."""
    if not b:
        return a
    if not a:
        return b
    seen = {key(m) for m in a["matches"]}
    extra = [m for m in b["matches"] if key(m) not in seen]
    if not extra:
        return a
    return {**a, "matches": a["matches"] + extra, "total": a.get("total", len(a["matches"])) + len(extra)}


def _case_pk(m):
    return m["case_key"].split(":")[1]


def _ndungu_count(result):
    """How many Ndung'u records this search matched (parcels for a name, findings for a parcel)."""
    kind = result.get("match_type")
    if kind in ("suggestions", "multiple"):
        return len(result["parcels"])
    if kind == "exact":
        return result["parcel"].findings.count()
    return 0


def _other_sources(source, result, litigation_info, gazette_info, eacc_info=None):
    """What the OTHER datasets hold for this same search. A pick-list is about one
    dataset, so without this a user could leave it thinking the term is unknown
    when it is, in fact, recorded elsewhere."""
    out = {}
    n = _ndungu_count(result)
    if source != "ndungu" and n:
        out["ndungu"] = n
    if source != "elc" and litigation_info:
        out["elc"] = litigation_info["total"]
    if source != "gazette" and gazette_info:
        out["gazette"] = gazette_info["total"]
    if source != "eacc" and eacc_info:
        out["eacc"] = eacc_info["total"]
    return out


def _results_count(parcel, litigation_info, source, gazette_info=None, eacc_info=None):
    """'Records matched' on the ledger: Ndung'u findings for a Ndung'u certificate,
    ELC cases for an ELC one (an ELC search has no parcel, so it was always 0)."""
    if source == "all":   # every record the report lists, across the datasets
        return ((parcel.findings.count() if parcel else 0)
                + (litigation_info["total"] if litigation_info else 0)
                + (gazette_info["total"] if gazette_info else 0)
                + (eacc_info["total"] if eacc_info else 0))
    if source == "eacc":
        return eacc_info["total"] if eacc_info else 0
    if source == "gazette":
        return gazette_info["total"] if gazette_info else 0
    if source == "elc":
        return litigation_info["total"] if litigation_info else 0
    return parcel.findings.count() if parcel else 0


class SearchView(APIView):
    """Primary search -> certificate generation. Logs every execution."""

    def get(self, request):
        q = (request.query_params.get("q") or "").strip()
        if len(q) < 2:
            return Response(
                {"detail": "Provide a Parcel ID, LR number, name or location (min 2 chars)."},
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        normalized = normalize_parcel_id(q)
        source = clean_source(request.query_params.get("source"))
        gazette_key = is_gazette_key(q)
        eacc_key = is_eacc_key(q)
        case_key = is_case_key(q) or gazette_key or eacc_key
        result = {"match_type": "none"} if case_key else run_search(q)
        # LR-conversion stays pure reference data, independent of the verdict.
        # ELC litigation now DOES factor into the verdict, alongside Ndung'u --
        # our "encumbrance" is Ndung'u OR ELC; conversion never decides it.
        conversion_info = find_conversions(q)
        litigation_info = None if gazette_key else find_litigation(q)
        gazette_info = find_gazette(q)
        eacc_info = None if gazette_key else (find_eacc(q) or (None if eacc_key else _eacc_by_other_number(conversion_info)))
        if eacc_key:                      # one chosen EACC record: the certificate is about it alone
            litigation_info = gazette_info = None
        # The same parcel under its other LR number (old <-> new): Ndung'u and ELC
        # records are filed under whichever number was current at the time.
        result = resolve_via_conversion(result, conversion_info)
        litigation_info = litigation_info or (None if gazette_key or eacc_key else _litigation_by_other_number(conversion_info))
        gazette_info = gazette_info or (None if gazette_key or eacc_key else _gazette_by_other_number(conversion_info))

        # Comprehensive search + possible Ndung'u matches: ask which record (free) before the
        # certificate, exactly as the Ndung'u search does. A chosen record joins the certificate.
        ndungu_selected = False
        ndungu_declined = 0
        if source == "all" and not case_key and result["match_type"] in ("suggestions", "multiple"):
            picked = _picked_parcel(result["parcels"], request.query_params.get("ndungu_pick"))
            if picked is not None:
                litigation_info = _merge_info(litigation_info, find_litigation(picked.parcel_id_clean), _case_pk)
                gazette_info = _merge_info(gazette_info, find_gazette(picked.parcel_id_clean),
                                           lambda m: m["case_key"])
                eacc_info = _merge_info(eacc_info, find_eacc(picked.parcel_id_clean), lambda m: m["case_key"])
                result = {"match_type": "exact", "parcel": picked}
                ndungu_selected = True
            elif request.query_params.get("ndungu_skip") == "1":
                ndungu_declined = len(result["parcels"])
            else:
                ref = log_search(q, normalized, len(result["parcels"]), "suggestions", dataset_source=source)
                payload = {
                    "status": "suggestions",
                    "list_kind": "all",
                    "metadata": _metadata(request, q, ref),
                    "message": (f"{len(result['parcels'])} Ndung'u record"
                                f"{' matches' if len(result['parcels']) == 1 else 's match'} this search. "
                                "Select the one you mean, or continue without a Ndung'u match."),
                    "suggestions": [suggestion_payload(p) for p in result["parcels"]],
                    "included_sources": {
                        "elc": litigation_info["total"] if litigation_info else 0,
                        "gazette": gazette_info["total"] if gazette_info else 0,
                        "eacc": eacc_info["total"] if eacc_info else 0,
                    },
                }
                if conversion_info:
                    payload["conversion_info"] = conversion_info
                return Response(payload)

        if source == "gazette" and not gazette_key and gazette_info \
                and gazette_info["match_basis"] == "proprietor" and len(gazette_info["matches"]) > 1:
            # A name matching several notices: list them (parcel and notice number only) and
            # let the user open one. The certificate is per notice.
            total = gazette_info["total"]
            ref = log_search(q, normalized, total, "suggestions", dataset_source=source)
            note = (f" Showing the first {len(gazette_info['matches'])}; add a word to narrow it."
                    if gazette_info["truncated"] else "")
            payload = {
                "status": "suggestions",
                "list_kind": "gazette",
                "metadata": _metadata(request, q, ref),
                "message": f"{total} Kenya Gazette notices match this search. Select the one you want to open.{note}",
                "suggestions": [gazette_list_item(m) for m in gazette_info["matches"]],
            }
            if conversion_info:
                payload["conversion_info"] = conversion_info
            others = _other_sources(source, result, litigation_info, gazette_info, eacc_info)
            if others:
                payload["other_sources"] = others
            return Response(payload)

        if source == "eacc" and not eacc_key and eacc_info \
                and eacc_info["match_basis"] == "name" and len(eacc_info["matches"]) > 1:
            # A name matching several EACC records: list them (parcel, party, action) and let the
            # user open one, exactly as for Gazette notices and ELC cases.
            total = eacc_info["total"]
            ref = log_search(q, normalized, total, "suggestions", dataset_source=source)
            note = (f" Showing the first {len(eacc_info['matches'])}; add a word to narrow it."
                    if eacc_info["truncated"] else "")
            payload = {
                "status": "suggestions",
                "list_kind": "eacc",
                "metadata": _metadata(request, q, ref),
                "message": f"{total} anti-corruption records match this search. Select the one you want to open.{note}",
                "suggestions": [eacc_list_item(m) for m in eacc_info["matches"]],
            }
            if conversion_info:
                payload["conversion_info"] = conversion_info
            others = _other_sources(source, result, litigation_info, gazette_info, eacc_info)
            if others:
                payload["other_sources"] = others
            return Response(payload)

        if source == "elc" and not case_key and litigation_info \
                and len(litigation_info["matches"]) > 1:
            # Several cases: list them (citation only) and let the user open one,
            # exactly as Ndung'u lists parcels. The certificate is per case.
            total = litigation_info["total"]
            ref = log_search(q, normalized, total, "suggestions", dataset_source=source)
            note = (f" Showing the first {len(litigation_info['matches'])}; add a word to narrow it."
                    if litigation_info["truncated"] else "")
            payload = {
                "status": "suggestions",
                "list_kind": "elc",
                "metadata": _metadata(request, q, ref),
                "message": f"{total} ELC cases match this search. Select the one you want to open.{note}",
                "suggestions": [case_list_item(m) for m in litigation_info["matches"]],
            }
            if conversion_info:
                payload["conversion_info"] = conversion_info
            others = _other_sources(source, result, litigation_info, gazette_info, eacc_info)
            if others:
                payload["other_sources"] = others
            return Response(payload)

        shown_id = (litigation_info["matches"][0]["case_citation"]
                    if case_key and litigation_info else q)
        if gazette_key and gazette_info:
            shown_id = gazette_info["matches"][0]["parcel"]
        if eacc_key and eacc_info:
            shown_id = eacc_info["matches"][0]["parcel"]
        if result.get("via_conversion"):
            shown_id = result["parcel"].parcel_id_clean  # the number the report filed it under

        if result["match_type"] in ("suggestions", "multiple") and source in ("elc", "gazette", "eacc", "all"):
            # One journey, one dataset: an ELC search never opens Ndung'u suggestions.
            # The term is looked up in the ELC index only; the Ndung'u matches are
            # reported as a count so the result can offer to switch.
            combined = build_combined_certificate(
                None, litigation_info, q, ndungu_suggestions=len(result["parcels"]),
                gazette_info=gazette_info, eacc_info=eacc_info,
                ndungu_candidates=None, ndungu_declined=ndungu_declined)
            shown = combined["overview"]["parcel"]
            ref = log_search(shown, normalized,
                             _results_count(None, litigation_info, source, gazette_info, eacc_info)
                             if source in ("gazette", "eacc", "all") else 0,
                             source_status(combined, source), None, dataset_source=source)
            combined["metadata"] = _metadata(request, shown, ref)
            if conversion_info:
                combined["conversion_info"] = conversion_info
            return Response(combined)

        if result["match_type"] in ("suggestions", "multiple"):
            ref = log_search(q, normalized, len(result["parcels"]), "suggestions",
                             dataset_source=source)
            payload = {
                "status": "suggestions",
                "metadata": _metadata(request, q, ref),
                "message": (
                    "No exact match. Did you mean one of these? "
                    "Select a parcel or refine with a location."
                ),
                "suggestions": [suggestion_payload(p) for p in result["parcels"]],
            }
            if conversion_info:
                payload["conversion_info"] = conversion_info
            if litigation_info:
                payload["litigation_info"] = litigation_info
            others = _other_sources(source, result, litigation_info, gazette_info, eacc_info)
            if others:
                payload["other_sources"] = others
            return Response(payload)

        parcel = result["parcel"] if result["match_type"] == "exact" else None
        combined = build_combined_certificate(parcel, litigation_info, shown_id, gazette_info=gazette_info,
                                              ndungu_selected=ndungu_selected, eacc_info=eacc_info)

        shown = combined["overview"]["parcel"]
        count = _results_count(parcel, litigation_info, source, gazette_info, eacc_info)
        ref = log_search(shown, normalized, count, source_status(combined, source),
                         parcel, dataset_source=source)
        combined["metadata"] = _metadata(request, shown, ref)
        if conversion_info:
            combined["conversion_info"] = conversion_info
        return Response(combined)


class CertificatePDFView(APIView):
    """POST a verified parcel id (or query) -> print-ready PDF binary."""

    def post(self, request):
        data = request.data or {}
        q = (data.get("parcel_id") or data.get("q") or "").strip()
        searched_term = (data.get("searched_term") or "").strip()
        if len(q) < 2:
            return Response(
                {"detail": "Provide 'parcel_id' (or 'q') of at least 2 characters."},
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        normalized = normalize_parcel_id(q)
        gazette_key = is_gazette_key(q)
        eacc_key = is_eacc_key(q)
        case_key = is_case_key(q) or gazette_key or eacc_key
        parcel = None if case_key else Parcel.objects.filter(
            Q(normalized_lr=normalized) | Q(parcel_id_clean__iexact=q)
        ).first()
        if parcel is None and not case_key:
            # Resolve Cf / Original / secondary-LR references the same way search does.
            alt = _parcels_by_alternate_id(q)
            if len(alt) == 1:
                parcel = alt[0]

        source = clean_source(data.get("source"))
        conversion_info = find_conversions(q)
        via_conversion = False
        if parcel is None and not case_key:
            parcel = resolve_via_conversion({"match_type": "none"}, conversion_info).get("parcel")
            via_conversion = parcel is not None
        litigation_info = None if gazette_key else (find_litigation(q) or (
            None if case_key else _litigation_by_other_number(conversion_info)))
        gazette_info = find_gazette(q) or (None if gazette_key or eacc_key else _gazette_by_other_number(conversion_info))
        eacc_info = None if gazette_key else (find_eacc(q) or (None if eacc_key else _eacc_by_other_number(conversion_info)))
        if eacc_key:                      # one chosen EACC record: the certificate is about it alone
            litigation_info = gazette_info = None
        shown_id = (litigation_info["matches"][0]["case_citation"]
                    if case_key and litigation_info else q)
        if gazette_key and gazette_info:
            shown_id = gazette_info["matches"][0]["parcel"]
        if eacc_key and eacc_info:
            shown_id = eacc_info["matches"][0]["parcel"]
        if via_conversion:
            shown_id = parcel.parcel_id_clean
        candidates = None
        selected = False
        declined = 0
        if source == "all" and parcel is None and not case_key:
            nearby = run_search(q)
            if nearby["match_type"] in ("suggestions", "multiple"):
                picked = _picked_parcel(nearby["parcels"], data.get("ndungu_pick"))
                if picked is not None:
                    # the record the user chose from the possible matches joins the certificate
                    parcel, selected = picked, True
                    litigation_info = _merge_info(litigation_info, find_litigation(picked.parcel_id_clean), _case_pk)
                    gazette_info = _merge_info(gazette_info, find_gazette(picked.parcel_id_clean),
                                               lambda m: m["case_key"])
                    eacc_info = _merge_info(eacc_info, find_eacc(picked.parcel_id_clean), lambda m: m["case_key"])
                elif data.get("ndungu_skip") in (True, "1", 1, "true"):
                    declined = len(nearby["parcels"])
                else:
                    # no choice made: list them as possible matches rather than print "no record" over them
                    candidates = [suggestion_payload(p) for p in nearby["parcels"]]
        cert = build_combined_certificate(parcel, litigation_info, shown_id, gazette_info=gazette_info,
                                          ndungu_suggestions=len(candidates or []) or declined,
                                          ndungu_candidates=candidates, ndungu_selected=selected,
                                          ndungu_declined=declined, eacc_info=eacc_info)
        cert["source"] = source  # the PDF is about this one dataset only
        # A completed manual review (token from the emailed link) upgrades the
        # litigation certificate's wording; ignored if it was for another parcel.
        review = active_review(data.get("review_token"), q) if source == "elc" else None
        if review:
            cert["review"] = review_payload(review)
        shown = cert["overview"]["parcel"]
        count = _results_count(parcel, litigation_info, source, gazette_info, eacc_info)
        ref = log_search(shown, normalized, count, source_status(cert, source),
                         parcel, dataset_source=source)

        # "Searched" is what the user typed; "Matched" is the record we resolved
        # to. Only carry Matched when it isn't a 1-to-1 match (e.g. name search).
        searched_display = display_term(searched_term) or shown
        meta = _metadata(request, searched_display, ref)
        if shown and shown.strip().lower() != searched_display.strip().lower():
            meta["matched_parcel_id"] = shown
        if selected and parcel is not None:
            # the Ndung'u record the user chose: the header says which record it is
            meta["matched_parcel_id"] = parcel.parcel_id_clean
        cert["metadata"] = meta

        if conversion_info:
            cert["conversion_info"] = conversion_info

        try:
            pdf = render_certificate_pdf(cert, meta)
        except OSError as exc:  # WeasyPrint native libs missing
            return Response(
                {"detail": f"PDF rendering unavailable: {exc}"},
                status=http_status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        filename = pdf_filename(cert, searched_display, source)
        resp = HttpResponse(pdf, content_type="application/pdf")
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp


class PageRequestThrottle(AnonRateThrottle):
    rate = "10/hour"  # public, unauthenticated, and it sends an email


class PageRequestView(APIView):
    """POST a certificate reference + how to reach the user -> emails support the
    request for the report pages behind that certificate. Nothing is stored; the
    reference, what was searched and what it matched go in the email."""

    throttle_classes = [PageRequestThrottle]

    def post(self, request):
        data = request.data or {}
        reference = (data.get("certificate_reference") or "").strip()
        contact = (data.get("contact") or "").strip()[:200]
        if not contact:
            return Response({"detail": "Enter an email address or phone number."},
                            status=http_status.HTTP_400_BAD_REQUEST)
        if "@" in contact:
            try:
                validate_email(contact)
            except ValidationError:
                return Response({"detail": "Enter a valid email address."},
                                status=http_status.HTTP_400_BAD_REQUEST)
        log = CertificateLog.objects.filter(certificate_reference=reference).first()
        if log is None:
            return Response({"detail": "Unknown certificate reference."},
                            status=http_status.HTTP_404_NOT_FOUND)
        searched = (data.get("searched") or "").strip()[:300] or log.searched_parcel_id
        matched = (data.get("matched") or "").strip()[:300] or log.searched_parcel_id
        pages = (data.get("pages") or "").strip()[:300]
        try:
            send_mail(
                subject=f"Report pages requested: {reference}",
                message=(
                    f"Certificate reference: {reference}\n"
                    f"Searched: {searched}\n"
                    f"Matched: {matched}\n"
                    f"Report pages: {pages or '-'}\n"
                    f"Contact: {contact}\n"
                ),
                from_email=None, recipient_list=[settings.SUPPORT_EMAIL],
            )
        except Exception:  # the request must not fail over a mail problem; it is logged
            import logging
            logging.getLogger(__name__).exception("Could not email support about %s", reference)
            return Response({"detail": "We couldn't send your request just now. Please try again."},
                            status=http_status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({"sent": True}, status=http_status.HTTP_201_CREATED)


class VerifyView(APIView):
    """Zero-auth public gateway resolving a reference against the ledger."""

    def get(self, request, reference):
        log = CertificateLog.objects.filter(
            certificate_reference=reference
        ).first()
        if not log:
            return Response(
                {"valid": False,
                 "detail": "No certificate found for this reference number."},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        return Response({
            "valid": True,
            "certificate_reference": log.certificate_reference,
            "searched_parcel_id": log.searched_parcel_id,
            "results_count": log.results_count,
            "status": log.status,
            "dataset_source": log.dataset_source,
            "timestamp": log.created_at.isoformat(),
        })
