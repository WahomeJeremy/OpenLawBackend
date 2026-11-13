from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import ManualReviewRequest


class ReviewRequestTests(TestCase):
    def setUp(self):
        cache.clear()  # throttle counters live in the cache
        self.url = reverse("litigation:review_request")

    def test_creates_a_pending_request(self):
        res = self.client.post(
            self.url,
            {"parcel_id": "209/11642", "certificate_reference": "OL-1",
             "contact_email": "a@b.co", "notes": "please check"},
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 201)
        req = ManualReviewRequest.objects.get()
        self.assertEqual(req.parcel_id, "209/11642")
        self.assertEqual(req.status, ManualReviewRequest.STATUS_PENDING)

    def test_needs_an_email_or_a_phone_number(self):
        res = self.client.post(self.url, {"parcel_id": "LR 1/2"}, content_type="application/json")
        self.assertEqual(res.status_code, 400)
        res = self.client.post(
            self.url, {"parcel_id": "LR 1/2", "contact_phone": "0712345678"}, content_type="application/json"
        )
        self.assertEqual(res.status_code, 201)

    def test_support_inbox_is_told(self):
        from django.core import mail
        self.client.post(self.url, {"parcel_id": "LR 1/2", "contact_email": "a@b.co"},
                         content_type="application/json")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("LR 1/2", mail.outbox[0].subject)

    def test_parcel_id_is_required(self):
        res = self.client.post(self.url, {"notes": "x", "contact_email": "a@b.co"}, content_type="application/json")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(ManualReviewRequest.objects.count(), 0)

    def test_rejects_a_malformed_email(self):
        res = self.client.post(
            self.url, {"parcel_id": "1/2", "contact_email": "nope"}, content_type="application/json"
        )
        self.assertEqual(res.status_code, 400)

    def test_is_throttled_after_ten_requests_an_hour(self):
        for _ in range(10):
            self.client.post(self.url, {"parcel_id": "1/2", "contact_email": "a@b.co"}, content_type="application/json")
        res = self.client.post(self.url, {"parcel_id": "1/2", "contact_email": "a@b.co"}, content_type="application/json")
        self.assertEqual(res.status_code, 429)


class FindLitigationPayloadTests(TestCase):
    def test_payload_carries_county_and_the_matched_identifier(self):
        from .models import ElcCase, ElcCaseIdentifier
        from .services import find_litigation
        from ndungu.services import normalize_parcel_id

        case = ElcCase.objects.create(
            case_citation="X v Y [2020] KEELC 1 (KLR)", county="Kajiado",
            location_details="Kitengela",
        )
        ElcCaseIdentifier.objects.create(
            case=case, raw_identifier="Plot No. 55/1",
            normalized_identifier=normalize_parcel_id("55/1"),
        )
        ElcCaseIdentifier.objects.create(
            case=case, raw_identifier="209/11642",
            normalized_identifier=normalize_parcel_id("209/11642"),
        )
        m = find_litigation("55/1")["matches"][0]
        self.assertEqual(m["county"], "Kajiado")
        self.assertEqual(m["matched_identifier"], "Plot No. 55/1")
        self.assertEqual(m["location_details"], "Kitengela")

    def test_each_sheet_tab_has_a_county(self):
        from .services import SHEET_COUNTIES, SHEET_EXPORT_URLS

        self.assertEqual(len(SHEET_COUNTIES), len(SHEET_EXPORT_URLS))

    def test_machakos_and_kwale_tabs_are_synced(self):
        from .services import SHEET_COUNTIES, SHEET_EXPORT_URLS

        by_county = dict(zip(SHEET_COUNTIES, SHEET_EXPORT_URLS))
        self.assertEqual(list(by_county), ["Nairobi", "Kajiado", "Machakos", "Kwale", "Kiambu"])
        self.assertTrue(by_county["Machakos"].endswith("Form%20Responses%203"))
        self.assertTrue(by_county["Kwale"].endswith("Form%20Responses%204"))
        self.assertTrue(by_county["Kiambu"].endswith("Form%20Responses%205"))


class ManualReviewWorkflowTests(TestCase):
    def setUp(self):
        from .models import ElcCase
        self.req = ManualReviewRequest.objects.create(
            parcel_id="209/11642", certificate_reference="NDR-1", contact_email="u@x.co",
        )
        self.case = ElcCase.objects.create(case_citation="A v B [2021] KEELC 9 (KLR)", source="manual")

    def test_completing_links_cases_stamps_and_emails(self):
        from django.core import mail
        from .services import complete_review, find_litigation, notify_user_review_ready

        self.req.outcome = ManualReviewRequest.OUTCOME_LITIGATION
        self.req.save()
        self.req.cases.add(self.case)
        complete_review(self.req)
        self.assertTrue(notify_user_review_ready(self.req))

        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "done")
        self.assertTrue(self.req.review_reference.startswith("MR-"))
        self.assertIsNotNone(self.req.notified_at)
        self.assertIn(self.req.access_token, mail.outbox[0].body)
        # ordinary searches now find the hand-added case too
        self.assertEqual(len(find_litigation("209/11642")["matches"]), 1)

    def test_staff_can_see_what_the_user_searched(self):
        from ndungu.models import CertificateLog
        from .services import original_search_summary

        self.assertEqual(original_search_summary(self.req), "")  # no ledger row yet
        CertificateLog.objects.create(
            certificate_reference="NDR-1", searched_parcel_id="Plot 209 / 11642",
            results_count=0, status="no_encumbrance", dataset_source="elc",
        )
        summary = original_search_summary(self.req)
        self.assertIn('"Plot 209 / 11642"', summary)
        self.assertIn("ELC Litigation", summary)

    def test_status_endpoint_is_token_gated(self):
        ok = self.client.get(reverse("litigation:review_status", args=[self.req.access_token]))
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["status"], "pending")
        bad = self.client.get(reverse("litigation:review_status", args=["nope"]))
        self.assertEqual(bad.status_code, 404)

    def test_sync_cleanup_spares_manual_cases(self):
        from .models import ElcCase
        ElcCase.objects.filter(source="sheet").delete()
        self.assertTrue(ElcCase.objects.filter(pk=self.case.pk).exists())

    def test_review_only_applies_to_its_own_parcel_and_when_done(self):
        from .services import active_review, complete_review
        self.req.outcome = ManualReviewRequest.OUTCOME_CLEAR
        self.req.save()
        self.assertIsNone(active_review(self.req.access_token, "209/11642"))  # not completed yet
        complete_review(self.req)
        self.assertIsNotNone(active_review(self.req.access_token, "209/11642"))
        self.assertIsNone(active_review(self.req.access_token, "1/2"))


class OversizedIdentifierTests(TestCase):
    """A cell that lists many parcels with commas must not become one giant identifier."""

    LONG = ("L.R No. 97/5262 police post, L.R No. 97/5265, D.O’s office, L.R No. 97/ 5264 chief’s office, "
            "L.R No. 97/5263 post office, Nairobi/Block 37/283 (former 209/22334), 209/6002/7, 12826, "
            + ", ".join(f"15400/{n}" for n in range(1, 120)))

    def test_an_oversized_cell_is_split_into_individual_parcel_numbers(self):
        from .services import MAX_IDENTIFIER_LEN, split_identifiers

        self.assertGreater(len(self.LONG), MAX_IDENTIFIER_LEN)
        pairs = split_identifiers(self.LONG)
        raws = [r for r, _ in pairs]
        for expected in ("97/5262", "97/5265", "97/5264", "209/6002/7", "12826", "15400/57",
                         "Nairobi/Block 37/283", "209/22334"):
            self.assertIn(expected, raws)
        self.assertNotIn("D.O’s office", " ".join(raws))      # words are not identifiers
        self.assertTrue(all(len(r) <= MAX_IDENTIFIER_LEN and len(n) <= MAX_IDENTIFIER_LEN for r, n in pairs))
        self.assertEqual(len(raws), len(set(raws)))             # no duplicates

    def test_ordinary_cells_are_untouched(self):
        from .services import split_identifiers

        self.assertEqual([r for r, _ in split_identifiers("L.R No. 209/11642; Title LR Ngong/Ngong/10915")],
                         ["L.R No. 209/11642", "Title LR Ngong/Ngong/10915"])
        self.assertEqual(split_identifiers("NONE"), [])

    def test_the_parcels_inside_a_long_list_are_now_findable(self):
        from .models import ElcCase, ElcCaseIdentifier
        from .services import find_litigation, split_identifiers

        case = ElcCase.objects.create(case_citation="Mua & 4 others v Dandora [2020] KEELC 1 (KLR)", county="Nairobi")
        for raw, norm in split_identifiers(self.LONG):
            ElcCaseIdentifier.objects.get_or_create(case=case, normalized_identifier=norm,
                                                    defaults={"raw_identifier": raw})
        self.assertEqual(len(find_litigation("15400/57")["matches"]), 1)
        self.assertEqual(len(find_litigation("97/5264")["matches"]), 1)


class SyncSurvivesBadRowsTests(TestCase):
    """PostgreSQL rejects over-long values (SQLite doesn't): one bad sheet row must not abort the sync."""

    def _run(self, rows):
        from django.core.management import call_command
        from unittest.mock import patch

        from .management.commands.sync_elc_litigation import Command

        with patch.object(Command, "_fetch_rows", return_value=rows):
            call_command("sync_elc_litigation", verbosity=0)

    def _row(self, **kw):
        row = {"Case Citation": "A v B [2025] KEELC 1 (KLR)", "URL Link": "https://x.org/a", "Court Station": "NAIROBI",
               "Judgement/Ruling Date": "19 February 2026", "Action": "Ruling", "Parties": "A; B",
               "Location Details": "Nairobi", "Case Outcome": "Dismissed", "Timestamp": "1/1/2026",
               "Title/Plot/Certificate/Allotment/Deed Plan Number": "209/11642"}
        row.update(kw)
        return row

    def test_overlong_values_are_clipped_and_oversized_identifier_cells_are_expanded(self):
        from django.db.models import CharField

        from .models import ElcCase, ElcCaseIdentifier

        ids_col = "Title/Plot/Certificate/Allotment/Deed Plan Number"
        rows = [
            self._row(**{"Court Station": "N" * 400, "Judgement/Ruling Date": "D" * 300, "Action": "R" * 120}),
            self._row(**{"Case Citation": "C v D [2025] KEELC 2 (KLR)",
                         ids_col: ", ".join(f"15400/{n}" for n in range(1, 150))}),
        ]
        self._run(rows)

        self.assertEqual(ElcCase.objects.count(), 2)  # nothing was dropped or aborted
        for model in (ElcCase, ElcCaseIdentifier):
            for f in model._meta.fields:
                if isinstance(f, CharField) and f.max_length:
                    longest = max((len(getattr(o, f.name) or "") for o in model.objects.all()), default=0)
                    self.assertLessEqual(longest, f.max_length, f"{model.__name__}.{f.name}")
        self.assertTrue(ElcCaseIdentifier.objects.filter(normalized_identifier="15400/77").exists())


class MultiParcelCellTests(TestCase):
    """Cells that join several parcels with 'and', '&' or commas become separate identifiers."""

    def _raws(self, cell):
        from .services import split_identifiers

        return [r for r, _ in split_identifiers(cell)]

    def test_and_ampersand_and_comma_joined_parcels_are_separated(self):
        self.assertEqual(self._raws("land reference numbers 14902/32 and 14902/41"), ["14902/32", "14902/41"])
        self.assertEqual(self._raws("Ngong/Ngong/1445 & Ngong/Ngong/94240"), ["Ngong/Ngong/1445", "Ngong/Ngong/94240"])
        self.assertEqual(self._raws("LR. No. 13658/4 & LR. No. 13658/13"), ["13658/4", "13658/13"])
        self.assertEqual(self._raws("209/11307, 209/11308 and 209/11309"), ["209/11307", "209/11308", "209/11309"])

    def test_old_roman_numeral_plots_and_block_references_survive(self):
        self.assertEqual(
            self._raws("Plot No. 36/VII/637 (Now Nairobi /Block 50/186), Plot No. 36/VII/638"),
            ["36/VII/637", "Nairobi/Block 50/186", "36/VII/638"],
        )
        self.assertEqual(self._raws("Nairobi Block 91/130/333 and 386"), ["Nairobi/Block 91/130/333"])
        self.assertEqual(self._raws("Nairobi/Block126/749,"), ["Nairobi/Block 126/749"])

    def test_single_parcels_and_unrecognised_items_are_left_as_written(self):
        self.assertEqual(self._raws("L.R No. 209/11642"), ["L.R No. 209/11642"])
        self.assertEqual(self._raws("Title LR Ngong/Ngong/10915"), ["Title LR Ngong/Ngong/10915"])
        self.assertEqual(self._raws("Plot No. 34, Karen"), ["Plot No. 34, Karen"])   # a comma, but no parcel number
        self.assertEqual(self._raws("209/1; 209/2"), ["209/1", "209/2"])             # semicolons still split

    def test_each_parcel_in_a_joined_cell_is_findable(self):
        from .models import ElcCase, ElcCaseIdentifier
        from .services import find_litigation, split_identifiers

        case = ElcCase.objects.create(case_citation="X v Y [2024] KEELC 5 (KLR)", county="Nairobi")
        for raw, norm in split_identifiers("land reference numbers 14902/32 and 14902/41"):
            ElcCaseIdentifier.objects.get_or_create(case=case, normalized_identifier=norm, defaults={"raw_identifier": raw})
        for q in ("14902/32", "14902/41"):
            self.assertEqual(len(find_litigation(q)["matches"]), 1, q)


class PartyNameSearchTests(TestCase):
    """A name or entity that matches no identifier is matched against case parties."""

    def _case(self, citation, parties, **kw):
        from .models import ElcCase

        return ElcCase.objects.create(case_citation=citation, parties=parties, **kw)

    def setUp(self):
        self._case("Mary Wamaitha Kaittany v Njeri Kariuki [2019] KEELC 1 (KLR)", "MARY WAMAITHA KAITTANY; NJERI KARIUKI")
        self._case("Mary Wanjiku v Peter Kaittany [2020] KEELC 2 (KLR)", "MARY WANJIKU; PETER KAITTANY")  # words in DIFFERENT parties
        self._case("Gachichio v Twin Properties Limited [2026] KEELC 3 (KLR)", "MWANGI GACHICHIO; TWIN PROPERTIES LIMITED;")

    def test_all_words_must_be_in_one_party(self):
        from .services import find_litigation

        r = find_litigation("Mary Kaittany")
        self.assertEqual(r["match_basis"], "parties")
        self.assertEqual([m["case_citation"][:22] for m in r["matches"]], ["Mary Wamaitha Kaittany"])

    def test_company_suffixes_do_not_have_to_match(self):
        from .services import find_litigation

        self.assertEqual(find_litigation("Twin Properties Ltd")["total"], 1)

    def test_short_or_generic_terms_do_not_search_names(self):
        from .services import find_litigation

        for term in ("ab", "the", "ltd", "x y"):
            self.assertIsNone(find_litigation(term), term)

    def test_a_parcel_number_is_never_name_searched(self):
        from .services import find_litigation

        self.assertIsNone(find_litigation("209/11642"))

    def test_an_identifier_match_wins_over_a_name_match(self):
        from .models import ElcCaseIdentifier
        from .services import find_litigation
        from ndungu.models import normalize_parcel_id

        case = self._case("Taxation Matter [2021] KEELC 9 (KLR)", "A; B")
        ElcCaseIdentifier.objects.create(case=case, raw_identifier="Taxation",
                                         normalized_identifier=normalize_parcel_id("Taxation"))
        r = find_litigation("Taxation")
        self.assertEqual(r["match_basis"], "identifier")

    def test_a_long_result_is_capped_but_reports_the_true_total(self):
        from .services import MAX_NAME_MATCHES, find_litigation

        for n in range(40):
            self._case(f"Kamau v Party{n} [2022] KEELC {n} (KLR)", f"JOHN KAMAU; PARTY{n}")
        r = find_litigation("John Kamau")
        self.assertEqual((len(r["matches"]), r["total"], r["truncated"]), (MAX_NAME_MATCHES, 40, True))


class CitationSearchTests(TestCase):
    """A case can be opened by its citation: neutral citation or reported title."""

    TITLE = ("Mwereni Group Ranch (Suing through Hassan Ngombeko Vudu as Chairman) v "
             "Lungalunga Land Control Board & another")

    def setUp(self):
        from .models import ElcCase, ElcCaseIdentifier
        # the sheet stores non-breaking spaces around the neutral citation
        self.case = ElcCase.objects.create(
            case_citation=self.TITLE + " [2025]\xa0KEELC\xa018641\xa0(KLR)", county="Kwale",
            parties="Mwereni Group Ranch (Suing through Hassan Ngombeko Vudu as Chairman); "
                    "Lungalunga Land Control Board; another")
        ElcCaseIdentifier.objects.create(
            case=self.case, raw_identifier="Kwale/Mwereni/14", normalized_identifier="KWALE/MWERENI/14")
        ElcCase.objects.create(case_citation="Other v Someone [2025]\xa0KEELC\xa0186410\xa0(KLR)")

    def _one(self, q):
        from .services import find_litigation
        info = find_litigation(q)
        self.assertIsNotNone(info, q)
        return info

    def test_the_full_citation_opens_the_case(self):
        info = self._one(self.TITLE + " [2025] KEELC 18641 (KLR)")
        self.assertEqual(info["match_basis"], "citation")
        self.assertEqual([m["county"] for m in info["matches"]], ["Kwale"])

    def test_the_neutral_citation_alone_opens_the_case(self):
        for q in ("[2025] KEELC 18641 (KLR)", "[2025] KEELC 18641", "[2025]KEELC18641"):
            self.assertEqual(self._one(q)["total"], 1, q)

    def test_the_reported_title_without_the_neutral_citation_opens_the_case(self):
        self.assertEqual(self._one(self.TITLE)["match_basis"], "citation")
        self.assertEqual(self._one(self.TITLE.lower())["total"], 1)

    def test_a_neutral_citation_number_is_not_matched_by_prefix(self):
        from .services import find_litigation
        self.assertIsNone(find_litigation("[2025] KEELC 1864"))   # 18641 / 186410 are other cases
        self.assertEqual(self._one("[2025] KEELC 186410")["matches"][0]["case_citation"].split(" [")[0],
                         "Other v Someone")

    def test_a_wrong_court_or_year_finds_nothing(self):
        from .services import find_litigation
        self.assertIsNone(find_litigation("[2024] KEELC 18641 (KLR)"))
        self.assertIsNone(find_litigation("[2025] KEHC 18641 (KLR)"))

    def test_parcel_and_name_searches_are_unchanged(self):
        self.assertEqual(self._one("Kwale/Mwereni/14")["match_basis"], "identifier")
        self.assertEqual(self._one("Lungalunga Land Control Board")["match_basis"], "parties")

    def test_the_case_opens_from_a_list_by_its_key(self):
        from .services import find_litigation
        info = find_litigation(f"elc-case:{self.case.pk}:c")
        self.assertEqual(info["match_basis"], "citation")

    def test_api_search_in_elc_mode_finds_it_by_citation(self):
        from django.urls import reverse
        res = self.client.get(reverse("ndungu:search"),
                              {"q": self.TITLE + " [2025] KEELC 18641 (KLR)", "source": "elc"})
        data = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertTrue(data["elc"]["found"])
        self.assertEqual(data["elc"]["match_basis"], "citation")


class OutcomeDisplayTests(TestCase):
    """Outcomes are stored as entered; only their display is tidied, and a printed
    certificate carries at most 600 characters, clearly marked when it is cut."""

    def test_ordinals_and_title_case_are_tidied_names_are_kept(self):
        from .services import tidy_outcome
        raw = ("That The Notice Of Motion Application Dated 26Th August, 2024 Partly Succeeds "
               "Purely For Purposes Of Preservation Of The Suit Property. B. That There Be An Order For "
               "Status Quo To Be Maintained By Kimani Until Hearing")
        out = tidy_outcome(raw, keep={"Kimani"})
        self.assertTrue(out.startswith("That the notice of motion application dated 26th August, 2024 partly succeeds"))
        self.assertIn("Suit Property".lower(), out.lower())
        self.assertIn(". B. That there be an order", out)        # sentence starts keep their capital
        self.assertIn("by Kimani until hearing", out)             # a party's name keeps its capital

    def test_short_title_case_becomes_sentence_case(self):
        from .services import tidy_outcome
        self.assertEqual(tidy_outcome("File Closed"), "File closed")
        self.assertEqual(tidy_outcome("No Final Orders"), "No final orders")

    def test_ordinary_text_is_left_exactly_as_entered(self):
        from .services import tidy_outcome
        for t in ("Allowed", "Dismissed", "Allowed in part", "The Motion partially succeeded and the court "
                  "granted the following orders: i. The amendments were disallowed and struck out."):
            self.assertEqual(tidy_outcome(t), t)
        self.assertEqual(tidy_outcome("  Dismissed \n with  costs "), "Dismissed with costs")
        self.assertEqual(tidy_outcome(None), "")

    def test_verdict_headline_only_when_the_text_clearly_starts_with_one(self):
        from .services import outcome_verdict
        self.assertEqual(outcome_verdict("Allowed"), "Allowed")
        self.assertEqual(outcome_verdict("Allowed in part with costs"), "Allowed in part")
        self.assertEqual(outcome_verdict("Struck out. The suit is bad."), "Struck out")
        self.assertEqual(outcome_verdict("The tenor and import of the Motion is..."), "")
        self.assertEqual(outcome_verdict("Counterclaim allowed"), "")

    def test_clip_keeps_short_text_and_cuts_long_text_at_a_sentence(self):
        from .services import MAX_OUTCOME_CHARS, clip_outcome
        self.assertEqual(clip_outcome("Dismissed"), ("Dismissed", False))
        long = " ".join(f"Order number {i} is made by the court." for i in range(60))
        cut, was_cut = clip_outcome(long)
        self.assertTrue(was_cut)
        self.assertLessEqual(len(cut), MAX_OUTCOME_CHARS)
        self.assertTrue(cut.endswith("."))                         # a whole sentence, not mid-word
        self.assertTrue(long.startswith(cut))                      # a true prefix: nothing reworded
        # never cut straight after a bare list marker ("... thereon. D.")
        body = "x" * 540 + " thereon. D. That the parties shall remain in possession " + "y" * 200
        cut3, _ = clip_outcome(body)
        self.assertFalse(cut3.rstrip().endswith(" D."))
        self.assertTrue(cut3.endswith("thereon."))
        one_run = "word " * 400
        cut2, cut_flag = clip_outcome(one_run)
        self.assertTrue(cut_flag)
        self.assertLessEqual(len(cut2), MAX_OUTCOME_CHARS)

    def test_the_stored_outcome_is_never_changed_only_the_payload(self):
        from .models import ElcCase
        from .services import _citation_payload
        c = ElcCase.objects.create(case_citation="A v B [2025] KEELC 1 (KLR)", outcome_status="File Closed")
        payload = _citation_payload(c)
        self.assertEqual(payload["outcome_status"], "File closed")
        c.refresh_from_db()
        self.assertEqual(c.outcome_status, "File Closed")

    def test_the_printed_certificate_cuts_a_long_outcome_and_says_so(self):
        from django.template.loader import render_to_string
        from ndungu.services import build_combined_certificate, build_pdf_context
        from .models import ElcCase, ElcCaseIdentifier
        from .services import find_litigation

        orders = " ".join(f"{i}. The respondent shall do act number {i} within thirty days." for i in range(1, 80))
        c = ElcCase.objects.create(case_citation="X v Y [2025] KEELC 5 (KLR)", county="Kwale",
                                   outcome_status="Allowed. " + orders, url_link="https://kenyalaw.org/x")
        short = ElcCase.objects.create(case_citation="P v Q [2025] KEELC 6 (KLR)", county="Kwale",
                                       outcome_status="Dismissed")
        for case in (c, short):
            ElcCaseIdentifier.objects.create(case=case, raw_identifier="Kwale/Test/1",
                                             normalized_identifier="KWALE/TEST/1")
        cert = build_combined_certificate(None, find_litigation("Kwale/Test/1"), "Kwale/Test/1")
        cert["source"] = "elc"
        html = render_to_string("ndungu/certificate.html", build_pdf_context(
            cert, {"searched_parcel_id": "Kwale/Test/1", "certificate_reference": "R",
                   "generated_display": "10 Nov 2026, 09:00 EAT"}))
        self.assertIn("Outcome continues", html)
        self.assertIn("at the source below", html)
        self.assertNotIn("number 79 within", html)                 # the tail was not printed
        self.assertIn(">Allowed<", html)                           # the verdict leads the table cell
        self.assertIn("Dismissed", html)                           # a short outcome is shown whole
        self.assertEqual(html.count("Outcome continues"), 1)       # only the long one is marked


class DuplicateRowsKeepEveryParcelTests(TestCase):
    """A case entered on two rows (sometimes with different parcels) must stay findable by all of them."""

    IDS = "Title/Plot/Certificate/Allotment/Deed Plan Number"

    def _row(self, parcels, cite="Dup v Case [2025] KEELC 77 (KLR)", **kw):
        row = {"Case Citation": cite, "URL Link": "https://x.org/a", "Court Station": "",
               "Judgement/Ruling Date": "19 December 2025", "Action": "Ruling", "Parties": "Dup; Case",
               "Location Details": "Thika", "Case Outcome": "Allowed", "Timestamp": "11/13/2026 10:27:19",
               self.IDS: parcels}
        row.update(kw)
        return row

    def _sync(self, *tabs):
        from unittest.mock import patch

        from django.core.management import call_command

        from .management.commands.sync_elc_litigation import Command
        padded = list(tabs) + [[]] * (5 - len(tabs))
        with patch.object(Command, "_fetch_rows", side_effect=padded):
            call_command("sync_elc_litigation", verbosity=0)

    def _parcels(self):
        from .models import ElcCase
        return set(ElcCase.objects.get(case_citation__startswith="Dup v Case")
                   .identifiers.values_list("normalized_identifier", flat=True))

    def test_two_rows_for_one_case_keep_the_parcels_of_both(self):
        from .models import ElcCase
        self._sync([self._row("Thika/Municipality/441; Ruiru/Block 2/10"),
                    self._row("Kiambaa/Kanunga/1038")])             # the second row has other parcels
        self.assertEqual(ElcCase.objects.filter(case_citation__startswith="Dup v Case").count(), 1)
        self.assertEqual(self._parcels(), {"THIKA/MUNICIPALITY/441", "RUIRU/BLOCK 2/10", "KIAMBAA/KANUNGA/1038"})

    def test_the_same_case_on_two_tabs_keeps_the_parcels_of_both_tabs(self):
        self._sync([self._row("A/B/1")], [], [self._row("C/D/2")])
        self.assertEqual(self._parcels(), {"A/B/1", "C/D/2"})

    def test_a_later_sync_still_replaces_the_list_so_corrections_are_picked_up(self):
        self._sync([self._row("A/B/1; E/F/3")])
        self.assertEqual(self._parcels(), {"A/B/1", "E/F/3"})
        self._sync([self._row("A/B/1")])                            # the sheet was corrected
        self.assertEqual(self._parcels(), {"A/B/1"})

    def test_a_new_kiambu_row_is_loaded_with_its_county(self):
        from .models import ElcCase
        self._sync([], [], [], [], [self._row("Thika/Municipality/441")])
        self.assertEqual(ElcCase.objects.get(case_citation__startswith="Dup v Case").county, "Kiambu")
