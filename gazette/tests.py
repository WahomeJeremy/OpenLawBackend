"""Kenya Gazette notice search: import, lookup, API journey and certificate."""
from django.core.management import call_command
from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse

from gazette.models import GazetteNotice
from gazette.services import find_gazette, is_gazette_key, parcel_keys


class GazetteDataTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("import_gazette", verbosity=0)


class ImportTests(GazetteDataTestCase):
    def test_both_issues_are_loaded(self):
        issues = set(GazetteNotice.objects.values_list("issue", flat=True))
        self.assertEqual(issues, {"Vol. CXXVIII—No. 1", "Vol. CXXVIII—No. 194"})
        self.assertGreater(GazetteNotice.objects.count(), 250)

    def test_import_is_repeatable_and_never_duplicates(self):
        before = GazetteNotice.objects.count()
        call_command("import_gazette", verbosity=0)
        self.assertEqual(GazetteNotice.objects.count(), before)

    def test_fields_are_typed(self):
        n = GazetteNotice.objects.get(notice_number=17572, notice_year=2026)
        self.assertEqual(n.objection_days, 60)
        self.assertEqual(n.county, "Kilifi")
        self.assertFalse(n.court_order)
        self.assertEqual(n.printed_pages, "5476")
        self.assertTrue(GazetteNotice.objects.filter(court_order=True).exists())


class ParcelKeyTests(TestCase):
    def test_original_and_former_numbers_are_keys_too(self):
        keys = parcel_keys("L.R. No. 12507/52 (Original No. 12507/34/11)")
        self.assertIn("12507/52", keys)
        self.assertIn("12507/34/11", keys)
        self.assertIn("DAGORETTI/KANGEMI/1576", parcel_keys("Nairobi/Block 64/1576 (formerly Dagoretti/Kangemi/1576)"))

    def test_an_unlabelled_bracketed_number_is_a_key_too(self):
        keys = parcel_keys("L.R. No. 1/475 (Nairobi/Block 19/62)")
        self.assertIn("1/475", keys)
        self.assertIn("NAIROBI/BLOCK 19/62", keys)
        self.assertNotIn("KIROBON", parcel_keys("Njoro/Njoro Block 5/437 (Ngondu)"))

    def test_key_forms(self):
        self.assertTrue(is_gazette_key("gazette-notice:12"))
        self.assertFalse(is_gazette_key("elc-case:12"))


class SearchTests(GazetteDataTestCase):
    def test_a_parcel_in_two_notices_returns_both(self):
        for q in ("L.R. No. 209/22207", "209/22207", "lr 209 / 22207"):
            info = find_gazette(q)
            self.assertEqual(info["match_basis"], "parcel", q)
            self.assertEqual(sorted(m["notice_no"] for m in info["matches"]),
                             ["17456 of 2026", "17459 of 2026"], q)

    def test_old_and_former_numbers_find_the_notice(self):
        self.assertEqual(find_gazette("12507/34/11")["matches"][0]["notice_no"], "17560 of 2026")
        self.assertEqual(find_gazette("Dagoretti/Kangemi/1576")["matches"][0]["notice_no"], "17460 of 2026")

    def test_a_notice_number_finds_its_parcels(self):
        for q in ("notice 17531", "Gazette Notice No. 17531", "17531 of 2026"):
            self.assertEqual(find_gazette(q)["total"], 3, q)  # a notice covering three parcels
        self.assertEqual(find_gazette("17531 of 2026")["match_basis"], "notice")

    def test_short_notice_numbers_work_for_the_earlier_issue(self):
        for q in ("notice 51", "51 of 2026", "Gazette Notice No. 51"):
            self.assertEqual(find_gazette(q)["match_basis"], "notice", q)
            self.assertEqual({m["notice_no"] for m in find_gazette(q)["matches"]}, {"51 of 2026"}, q)

    def test_plot_and_parcel_wordings_are_found_by_their_lr_number(self):
        self.assertEqual(find_gazette("L.R. No. 15099")["matches"][0]["notice_no"], "60 of 2026")
        self.assertEqual(find_gazette("28867/1")["matches"][0]["notice_no"], "59 of 2026")

    def test_a_bare_number_is_a_parcel_not_a_notice_number(self):
        self.assertIsNone(find_gazette("17531"))

    def test_a_proprietor_name_finds_their_notices(self):
        info = find_gazette("Ludovica Cipolla")
        self.assertEqual(info["match_basis"], "proprietor")
        self.assertEqual(info["total"], 4)
        self.assertEqual(find_gazette("ludovica cipolla")["total"], 4)

    def test_nothing_matches_nothing(self):
        self.assertIsNone(find_gazette("99999/99999"))
        self.assertIsNone(find_gazette(""))
        self.assertIsNone(find_gazette("Nobody Atallnamed"))


class ApiJourneyTests(GazetteDataTestCase):
    def _get(self, q, source="gazette"):
        return self.client.get(reverse("ndungu:search"), {"q": q, "source": source})

    def test_a_parcel_search_returns_a_certificate_with_its_notices(self):
        res = self._get("209/22207")
        data = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertTrue(data["gazette"]["found"])
        self.assertEqual(data["gazette"]["total"], 2)
        self.assertEqual(data["gazette"]["match_basis"], "parcel")
        # the other datasets are still reported, so the source can be switched
        self.assertIn("elc", data)
        self.assertIn("ndungu", data)

    def test_a_nil_search_says_so(self):
        data = self._get("99999/99999").json()
        self.assertFalse(data["gazette"]["found"])
        self.assertIn("No Kenya Gazette notice recorded", data["gazette"]["nil_statement"])

    def test_the_ledger_remembers_the_dataset(self):
        data = self._get("209/22207").json()
        ref = data["metadata"]["certificate_reference"]
        v = self.client.get(reverse("ndungu:verify", args=[ref])).json()
        self.assertEqual(v["dataset_source"], "gazette")
        self.assertEqual(v["status"], "encumbrance_found")
        self.assertEqual(v["results_count"], 2)
        nil = self._get("99999/99999").json()["metadata"]["certificate_reference"]
        self.assertEqual(self.client.get(reverse("ndungu:verify", args=[nil])).json()["status"], "no_encumbrance")

    def test_a_name_with_several_notices_is_listed_and_one_can_be_opened(self):
        data = self._get("Ludovica Cipolla").json()
        self.assertEqual(data["status"], "suggestions")
        self.assertEqual(data["list_kind"], "gazette")
        self.assertEqual(len(data["suggestions"]), 4)
        key = data["suggestions"][0]["parcel_id"]
        self.assertTrue(key.startswith("gazette-notice:"))
        opened = self._get(key).json()
        self.assertEqual(opened["gazette"]["total"], 1)
        self.assertEqual(opened["gazette"]["match_basis"], "notice")

    def test_the_gazette_journey_never_returns_ndungu_suggestions(self):
        data = self._get("NSSF").json()          # a name with Ndung'u matches but no Gazette notice
        self.assertNotEqual(data.get("status"), "suggestions")
        self.assertFalse(data["gazette"]["found"])

    def test_other_sources_are_unaffected(self):
        data = self._get("209/22207", source="ndungu").json()
        self.assertIn("overview", data)
        self.assertEqual(self.client.get(reverse("ndungu:search"), {"q": "209/22207"}).status_code, 200)


class CertificateTests(GazetteDataTestCase):
    def _html(self, q):
        from ndungu.services import build_combined_certificate, build_pdf_context

        cert = build_combined_certificate(None, None, q, gazette_info=find_gazette(q))
        cert["source"] = "gazette"
        meta = {"searched_parcel_id": q, "certificate_reference": "REF-1",
                "generated_display": "9 Nov 2026, 10:00 EAT"}
        return render_to_string("ndungu/certificate.html", build_pdf_context(cert, meta))

    def test_found_certificate_lists_the_notices_with_their_own_title(self):
        html = self._html("209/22207")
        self.assertIn("Kenya Gazette Search Certificate", html)
        self.assertIn("Schedule of notices", html)
        self.assertIn("No. 17456 of 2026", html)
        self.assertIn("Vol. CXXVIII—No. 194", html)
        self.assertIn("Gazette notice found", html)
        # not the other certificates' wording
        self.assertNotIn("Property Litigation Search Certificate", html)
        self.assertNotIn("Certificate of Search on the Ndung", html)

    def test_nil_certificate_and_disclaimer(self):
        html = self._html("99999/99999")
        self.assertIn("No Gazette notice found", html)
        self.assertIn("currently indexed by Landledger Ltd", html)
        self.assertIn("does not constitute legal advice", html)
        self.assertNotIn("proprietor names only", html)

    def test_name_certificate_carries_the_name_caution(self):
        self.assertIn("proprietor names only", self._html("Ludovica Cipolla"))

    def test_pdf_endpoint_returns_a_pdf_with_the_gazette_filename(self):
        res = self.client.post(reverse("ndungu:certificate"),
                               {"parcel_id": "209/22207", "searched_term": "209/22207", "source": "gazette"},
                               content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content[:5], b"%PDF-")
        self.assertIn("Gazette_Search_Certificate_209-22207_Notice_Found.pdf", res["Content-Disposition"])


class ComprehensiveReportTests(GazetteDataTestCase):
    """source=all: every dataset in one certificate, with its own ledger entry and title."""

    PARCEL = "209/22207"      # two Gazette notices; given a Ndung'u finding and an ELC case below

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from litigation.models import ElcCase, ElcCaseIdentifier
        from ndungu import services
        from ndungu.tests import make_finding, make_parcel

        cls.parcel = make_parcel(cls.PARCEL, display=cls.PARCEL)
        make_finding(cls.parcel, "all-r1")
        case = ElcCase.objects.create(case_citation="Otieno v Registrar [2024] KEELC 99 (KLR)", county="Nairobi",
                                      outcome_status="Allowed")
        ElcCaseIdentifier.objects.create(case=case, raw_identifier=cls.PARCEL,
                                         normalized_identifier=services.normalize_parcel_id(cls.PARCEL))

    def _get(self, q, source="all"):
        return self.client.get(reverse("ndungu:search"), {"q": q, "source": source})

    def test_one_search_returns_every_dataset(self):
        data = self._get(self.PARCEL).json()
        self.assertTrue(data["ndungu"]["found"])
        self.assertTrue(data["elc"]["found"])
        self.assertTrue(data["gazette"]["found"])
        self.assertEqual(data["gazette"]["total"], 2)

    def test_the_ledger_counts_every_record_and_remembers_the_source(self):
        ref = self._get(self.PARCEL).json()["metadata"]["certificate_reference"]
        v = self.client.get(reverse("ndungu:verify", args=[ref])).json()
        self.assertEqual(v["dataset_source"], "all")
        self.assertEqual(v["status"], "encumbrance_found")
        self.assertEqual(v["results_count"], 1 + 1 + 2)         # 1 Ndung'u finding + 1 case + 2 notices

    def test_a_dataset_with_nothing_does_not_make_the_report_nil(self):
        # a Gazette-only parcel: the report is still 'found'
        data = self._get("Kisumu/Chiga/2542").json()
        self.assertFalse(data["ndungu"]["found"])
        ref = data["metadata"]["certificate_reference"]
        self.assertEqual(self.client.get(reverse("ndungu:verify", args=[ref])).json()["status"], "encumbrance_found")

    def test_nothing_anywhere_is_a_nil_report(self):
        data = self._get("99999/99999").json()
        ref = data["metadata"]["certificate_reference"]
        v = self.client.get(reverse("ndungu:verify", args=[ref])).json()
        self.assertEqual((v["dataset_source"], v["status"], v["results_count"]), ("all", "no_encumbrance", 0))

    def test_a_name_gives_one_certificate_not_a_pick_list(self):
        data = self._get("Ludovica Cipolla").json()              # 4 Gazette notices for this name
        self.assertNotEqual(data.get("status"), "suggestions")
        self.assertEqual(data["gazette"]["total"], 4)

    def _html(self, q):
        from ndungu.services import build_combined_certificate, build_pdf_context
        from litigation.services import find_litigation
        parcel = type(self.parcel).objects.filter(parcel_id_clean=q).first()
        cert = build_combined_certificate(parcel, find_litigation(q), q, gazette_info=find_gazette(q))
        cert["source"] = "all"
        meta = {"searched_parcel_id": q, "certificate_reference": "REF-9", "generated_display": "10 Nov 2026, 10:00 EAT"}
        return render_to_string("ndungu/certificate.html", build_pdf_context(cert, meta))

    def test_the_certificate_has_a_summary_and_a_section_for_each_dataset(self):
        html = self._html(self.PARCEL)
        self.assertIn("Comprehensive Search Certificate", html)
        self.assertIn("Records found in 3 of 3 sources", html)
        for heading in ("Summary of results", "1. Ndung", "2. ELC litigation", "3. Kenya Gazette"):
            self.assertIn(heading, html)
        self.assertIn("Otieno v Registrar", html)
        self.assertIn("No. 17459 of 2026", html)
        self.assertIn("does not constitute legal advice", html)

    def test_a_nil_certificate_says_so_for_every_dataset(self):
        html = self._html("99999/99999")
        self.assertIn("No records found", html)
        self.assertEqual(html.count("Nil &mdash;"), 3)          # the ELC, Gazette and EACC sections
        self.assertIn("No encumbrance recorded", html)           # the Ndung'u statement

    def test_the_single_source_certificates_are_unchanged(self):
        from ndungu.services import build_combined_certificate, build_pdf_context
        cert = build_combined_certificate(None, None, "99999/99999", gazette_info=None)
        for source in ("ndungu", "elc", "gazette"):
            cert["source"] = source
            html = render_to_string("ndungu/certificate.html", build_pdf_context(
                cert, {"searched_parcel_id": "99999/99999", "certificate_reference": "R", "generated_display": "x"}))
            self.assertNotIn("Summary of results", html, source)
            self.assertNotIn("Comprehensive Search Certificate", html, source)

    def test_pdf_endpoint_names_the_file_for_the_comprehensive_report(self):
        res = self.client.post(reverse("ndungu:certificate"),
                               {"parcel_id": self.PARCEL, "searched_term": self.PARCEL, "source": "all"},
                               content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content[:5], b"%PDF-")
        self.assertIn("Comprehensive_Search_Certificate_209-22207_Records_Found.pdf", res["Content-Disposition"])
        nil = self.client.post(reverse("ndungu:certificate"),
                               {"parcel_id": "99999/99999", "source": "all"}, content_type="application/json")
        self.assertIn("Comprehensive_Search_Certificate_99999-99999_No_Record.pdf", nil["Content-Disposition"])


class OtherSourceHintTests(GazetteDataTestCase):
    """A search that lists matches in one dataset still tells the user what the others hold."""

    NAME = "Ludovica Cipolla"        # 4 Gazette notices; given 2 Ndung'u parcels and 2 ELC cases below

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from litigation.models import ElcCase
        from ndungu.models import Finding
        from ndungu.tests import make_parcel

        for i in (1, 2):
            p = make_parcel(f"narrative::cipolla-{i}", display=f"Cipolla plot {i}", ptype="narrative")
            Finding.objects.create(parcel=p, record_id=f"cip-{i}", current_holder=cls.NAME, location="Malindi",
                                   flag_category="x", source_volume="1", source_page="1")
            ElcCase.objects.create(case_citation=f"{cls.NAME} v Registrar {i} [2024] KEELC {50 + i} (KLR)",
                                   parties=f"{cls.NAME}; Registrar", county="Kilifi")

    def _get(self, source, q=None):
        return self.client.get(reverse("ndungu:search"), {"q": q or self.NAME, "source": source}).json()

    def test_the_ndungu_pick_list_mentions_elc_and_the_gazette(self):
        data = self._get("ndungu")
        self.assertEqual(data["status"], "suggestions")
        self.assertEqual(data["other_sources"], {"elc": 2, "gazette": 4})

    def test_the_elc_pick_list_mentions_ndungu_and_the_gazette(self):
        data = self._get("elc")
        self.assertEqual(data["list_kind"], "elc")
        self.assertEqual(data["other_sources"], {"ndungu": 2, "gazette": 4})

    def test_the_gazette_pick_list_mentions_ndungu_and_elc(self):
        data = self._get("gazette")
        self.assertEqual(data["list_kind"], "gazette")
        self.assertEqual(data["other_sources"], {"ndungu": 2, "elc": 2})

    def test_a_list_with_nothing_elsewhere_carries_no_hint(self):
        # four notices for this proprietor, and nothing in the other two datasets
        data = self._get("gazette", "Evans Amalemba Jumba")
        self.assertEqual(data["list_kind"], "gazette")
        self.assertNotIn("other_sources", data)

    def test_certificates_still_carry_every_dataset(self):
        data = self._get("gazette", "209/22207")
        for key in ("ndungu", "elc", "gazette"):
            self.assertIn(key, data)


class PossibleMatchTests(GazetteDataTestCase):
    """The comprehensive search must never say 'no record' over a near-match in the Ndung'u Report."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from litigation.models import ElcCase
        from ndungu.models import Finding
        from ndungu.tests import make_parcel

        p = make_parcel("11927/8", display="11927/8")
        Finding.objects.create(parcel=p, record_id="mk-1", current_holder="Mary Wamatha Kaittany",
                               location="Nairobi", flag_category="x", source_volume="1", source_page="1")
        ElcCase.objects.create(case_citation="Mary Wamaitha Kaittany v Njeri Kariuki [2019] KEELC 68 (KLR)",
                               parties="MARY WAMAITHA KAITTANY; NJERI KARIUKI", county="Nairobi")

    def _data(self, q, source="all"):
        return self.client.get(reverse("ndungu:search"), {"q": q, "source": source}).json()

    def _pdf_html(self, q):
        from litigation.services import find_litigation
        from ndungu.services import build_combined_certificate, build_pdf_context, run_search, suggestion_payload

        r = run_search(q)
        cands = [suggestion_payload(p) for p in r.get("parcels", [])]
        cert = build_combined_certificate(None, find_litigation(q), q, ndungu_suggestions=len(cands),
                                          gazette_info=find_gazette(q), ndungu_candidates=cands)
        cert["source"] = "all"
        return render_to_string("ndungu/certificate.html", build_pdf_context(
            cert, {"searched_parcel_id": q, "certificate_reference": "R", "generated_display": "x"}))

    def test_the_comprehensive_search_first_asks_which_ndungu_record_free_of_charge(self):
        data = self._data("Mary Kaittany")
        self.assertEqual(data["status"], "suggestions")          # a pick-list, not a certificate
        self.assertEqual(data["list_kind"], "all")
        self.assertEqual(data["suggestions"][0]["parcel_id"], "11927/8")
        self.assertIn("Kaittany", data["suggestions"][0]["context"])
        self.assertEqual(data["included_sources"], {"elc": 1, "gazette": 0, "eacc": 0})   # what the certificate will also hold
        ref = data["metadata"]["certificate_reference"]
        self.assertEqual(self.client.get(reverse("ndungu:verify", args=[ref])).json()["status"], "suggestions")

    def test_the_other_journeys_do_not_carry_them(self):
        self.assertNotIn("candidates", self._data("Mary Kaittany", "elc")["ndungu"])
        self.assertNotIn("candidates", self._data("Mary Kaittany", "gazette")["ndungu"])
        self.assertNotEqual(self._data("Mary Kaittany", "elc").get("list_kind"), "all")

    def test_the_certificate_lists_them_as_possible_matches_not_as_no_record(self):
        html = self._pdf_html("Mary Kaittany")
        self.assertIn("Possible matches (not confirmed)", html)
        self.assertIn("11927/8", html)
        self.assertIn("Mary Wamatha Kaittany", html)
        self.assertIn("1 possible match", html)                 # in the summary table
        self.assertIn("1 possible Ndung", html)                 # in the banner, beside the ELC finding
        self.assertIn("possible matches are not confirmed findings", html)

    def test_only_candidates_means_no_confirmed_records_not_no_records(self):
        from litigation.models import ElcCase
        ElcCase.objects.all().delete()                           # leave only the Ndung'u near-match
        html = self._pdf_html("Mary Kaittany")
        self.assertIn("No confirmed records found", html)
        self.assertNotIn("No records found", html)
        self.assertIn("1 possible match", html)

    def test_the_ledger_says_suggestions_when_nothing_is_confirmed(self):
        from litigation.models import ElcCase
        ElcCase.objects.all().delete()
        ref = self._data("Mary Kaittany")["metadata"]["certificate_reference"]
        self.assertEqual(self.client.get(reverse("ndungu:verify", args=[ref])).json()["status"], "suggestions")

    def test_the_pdf_endpoint_includes_them_too(self):
        res = self.client.post(reverse("ndungu:certificate"),
                               {"parcel_id": "Mary Kaittany", "searched_term": "Mary Kaittany", "source": "all"},
                               content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content[:5], b"%PDF-")

    def test_a_name_with_no_near_match_anywhere_is_still_no_records(self):
        html = self._pdf_html("Nobody Atallnamed")
        self.assertIn("No records found", html)
        self.assertNotIn("Possible matches", html)


class PickFlowTests(GazetteDataTestCase):
    """The user's choice among possible Ndung'u matches becomes part of the one comprehensive certificate."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from litigation.models import ElcCase, ElcCaseIdentifier
        from ndungu import services
        from ndungu.models import Finding
        from ndungu.tests import make_parcel

        p = make_parcel("11927/8", display="11927/8")
        Finding.objects.create(parcel=p, record_id="pf-1", current_holder="Mary Wamatha Kaittany", location="Nairobi",
                               flag_category="irregular_municipal_allocation", source_volume="1", source_page="170",
                               commission_recommendation="Investigate")
        # a case that matches the typed NAME, and one that cites the chosen PARCEL but not the name
        ElcCase.objects.create(case_citation="Mary Wamaitha Kaittany v Njeri Kariuki [2019] KEELC 68 (KLR)",
                               parties="MARY WAMAITHA KAITTANY; NJERI KARIUKI", county="Nairobi")
        by_parcel = ElcCase.objects.create(case_citation="Estate of Someone Else v Registrar [2021] KEELC 9 (KLR)",
                                           parties="ESTATE OF SOMEONE ELSE; REGISTRAR", county="Nairobi")
        ElcCaseIdentifier.objects.create(case=by_parcel, raw_identifier="11927/8",
                                         normalized_identifier=services.normalize_parcel_id("11927/8"))

    def _get(self, **extra):
        return self.client.get(reverse("ndungu:search"), {"q": "Mary Kaittany", "source": "all", **extra}).json()

    def test_choosing_a_record_gives_one_certificate_containing_it(self):
        d = self._get(ndungu_pick="11927/8")
        self.assertNotEqual(d.get("status"), "suggestions")
        self.assertTrue(d["ndungu"]["found"])
        self.assertTrue(d["ndungu"]["selected_from_possible"])
        self.assertEqual(d["ndungu"]["tier_a_summary"]["matched_parcel_id"], "11927/8")

    def test_the_elc_section_holds_the_typed_search_plus_the_chosen_parcel_without_duplicates(self):
        cases = [m["case_citation"] for m in self._get(ndungu_pick="11927/8")["elc"]["matches"]]
        self.assertEqual(len(cases), 2)
        self.assertTrue(any("Wamaitha Kaittany v Njeri" in c for c in cases))      # from what was typed
        self.assertTrue(any("Estate of Someone Else" in c for c in cases))         # cites the chosen parcel
        self.assertEqual(self._get(ndungu_pick="11927/8")["elc"]["total"], 2)

    def test_the_ledger_counts_the_chosen_record_and_is_a_found_certificate(self):
        d = self._get(ndungu_pick="11927/8")
        v = self.client.get(reverse("ndungu:verify", args=[d["metadata"]["certificate_reference"]])).json()
        self.assertEqual((v["dataset_source"], v["status"]), ("all", "encumbrance_found"))
        self.assertEqual(v["results_count"], 1 + 2 + 0)         # 1 Ndung'u finding + 2 cases + no notices

    def test_only_a_record_that_was_offered_can_be_chosen(self):
        d = self._get(ndungu_pick="209/22207")                    # a real parcel, but never offered for this search
        self.assertEqual(d["status"], "suggestions")              # the pick-list again
        self.assertNotIn("ndungu", d)

    def test_continuing_without_a_match_says_so_and_reports_no_finding(self):
        d = self._get(ndungu_skip="1")
        self.assertFalse(d["ndungu"]["found"])
        self.assertEqual(d["ndungu"]["possible_declined"], 1)
        self.assertNotIn("candidates", d["ndungu"])
        self.assertTrue(d["elc"]["found"])

    def _pdf(self, **extra):
        res = self.client.post(reverse("ndungu:certificate"),
                               {"parcel_id": "Mary Kaittany", "searched_term": "Mary Kaittany", "source": "all", **extra},
                               content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content[:5], b"%PDF-")
        return res

    def test_the_pdf_for_a_chosen_record_is_a_found_comprehensive_certificate(self):
        res = self._pdf(ndungu_pick="11927/8")
        self.assertIn("Comprehensive_Search_Certificate_MaryKaittany_Records_Found.pdf", res["Content-Disposition"])

    def test_the_pdf_header_names_the_chosen_record(self):
        from unittest import mock

        from ndungu import views

        captured = {}
        real = views.render_certificate_pdf

        def spy(cert, meta):
            captured.update(meta)
            return real(cert, meta)

        with mock.patch.object(views, "render_certificate_pdf", spy):
            self._pdf(ndungu_pick="11927/8")
        self.assertEqual(captured["matched_parcel_id"], "11927/8")
        self.assertEqual(captured["searched_parcel_id"], "Mary Kaittany")

    def test_the_pdf_when_the_user_continued_without_a_match(self):
        self._pdf(ndungu_skip="1")

    def test_the_certificate_html_says_the_record_was_selected_from_possible_matches(self):
        from django.template.loader import render_to_string
        from litigation.services import find_litigation
        from ndungu.models import Parcel
        from ndungu.services import build_combined_certificate, build_pdf_context
        cert = build_combined_certificate(Parcel.objects.get(parcel_id_clean="11927/8"), find_litigation("Mary Kaittany"),
                                          "Mary Kaittany", gazette_info=None, ndungu_selected=True)
        cert["source"] = "all"
        html = render_to_string("ndungu/certificate.html", build_pdf_context(cert, {
            "searched_parcel_id": "Mary Kaittany", "matched_parcel_id": "11927/8",
            "certificate_reference": "R", "generated_display": "x"}))
        self.assertIn("selected by the user from the possible matches", html)
        self.assertIn("Matched Ndung", html)
        self.assertIn("11927/8", html)
        self.assertIn("1 entry found (selected)", html)
        self.assertIn("possible matches are not confirmed findings", html)

    def test_the_declined_certificate_html_records_that_matches_were_offered(self):
        from django.template.loader import render_to_string
        from ndungu.services import build_combined_certificate, build_pdf_context
        cert = build_combined_certificate(None, None, "Mary Kaittany", ndungu_suggestions=1, ndungu_declined=1)
        cert["source"] = "all"
        html = render_to_string("ndungu/certificate.html", build_pdf_context(cert, {
            "searched_parcel_id": "Mary Kaittany", "certificate_reference": "R", "generated_display": "x"}))
        self.assertIn("1 possible Ndung", html)
        self.assertIn("was offered and not selected", html)
        self.assertNotIn("Possible matches (not confirmed)", html)
