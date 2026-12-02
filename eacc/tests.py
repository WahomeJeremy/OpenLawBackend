from django.test import TestCase
from rest_framework.test import APIClient

from .models import EaccRecord
from .services import encode_keys, find_eacc, parcel_keys


def make(cid, parcel, party="", institution="", description=""):
    return EaccRecord.objects.create(
        certificate_id=cid, parcel=parcel, search_keys=encode_keys(parcel_keys(parcel)),
        party=party, institution=institution, description=description,
        action="Asset traced", report_name="EACC Annual Report 2020/2021", report_year_end=2021)


class FindEaccTests(TestCase):
    def setUp(self):
        make("EACC00001", "L.R. No. 24968/2, Karen", "Kaskazi Traders Ltd (acquired by)", "National Hospital Insurance Fund")
        make("EACC00002", "Not specified - Kenya Railways land, Taveta", "Stanley Owuor (accused)", "Kenya Railways")

    def test_parcel_matches_on_any_printed_form(self):
        for q in ("24968/2", "LR 24968/2", "L.R. No. 24968 / 2"):
            self.assertEqual(find_eacc(q)["matches"][0]["certificate_id"], "EACC00001", q)
        self.assertEqual(find_eacc("24968/2")["match_basis"], "parcel")

    def test_certificate_id_and_name(self):
        self.assertEqual(find_eacc("eacc00002")["match_basis"], "certificate")
        r = find_eacc("Kenya Railways")
        self.assertEqual((r["match_basis"], r["total"]), ("name", 1))

    def test_unknown_term_is_none(self):
        self.assertIsNone(find_eacc("99999/9"))
        self.assertIsNone(find_eacc(""))


class EaccSearchApiTests(TestCase):
    def setUp(self):
        make("EACC00001", "L.R. No. 24968/2, Karen", "Kaskazi Traders Ltd")
        self.c = APIClient(HTTP_HOST="localhost")

    def test_eacc_source_certificate_and_comprehensive_section(self):
        for source in ("eacc", "all"):
            d = self.c.get("/api/ndungu/search/", {"q": "24968/2", "source": source}).json()
            self.assertTrue(d["eacc"]["found"])        # the top-level status stays Ndung'u OR ELC, as for the Gazette
            self.assertEqual(d["eacc"]["total"], 1)

    def test_nil_and_other_sources_do_not_count_eacc(self):
        d = self.c.get("/api/ndungu/search/", {"q": "11111/1", "source": "eacc"}).json()
        self.assertFalse(d["eacc"]["found"])
        self.assertIn("No anti-corruption record", d["eacc"]["nil_statement"])
        d = self.c.get("/api/ndungu/search/", {"q": "24968/2", "source": "gazette"}).json()
        self.assertEqual(d["status"], "no_encumbrance")        # the gazette certificate is about the gazette only


class EaccPickListTests(TestCase):
    def setUp(self):
        make("EACC00001", "L.R. No. 111/1", "Kenya Railways staff", "Kenya Railways")
        make("EACC00002", "L.R. No. 222/2", "Other party", "Kenya Railways Corporation")
        self.c = APIClient(HTTP_HOST="localhost")

    def test_a_name_matching_several_records_returns_a_list_then_opens_one(self):
        d = self.c.get("/api/ndungu/search/", {"q": "Kenya Railways", "source": "eacc"}).json()
        self.assertEqual((d["status"], d["list_kind"]), ("suggestions", "eacc"))
        self.assertEqual(len(d["suggestions"]), 2)
        first = d["suggestions"][0]
        self.assertTrue(first["parcel_id"].startswith("eacc:"))
        self.assertIn("Kenya Railways", first["display"] + first["context"])
        one = self.c.get("/api/ndungu/search/", {"q": first["parcel_id"], "source": "eacc"}).json()
        self.assertTrue(one["eacc"]["found"])
        self.assertEqual(one["eacc"]["total"], 1)
        pdf = self.c.post("/api/ndungu/certificate/", {"parcel_id": first["parcel_id"], "source": "eacc"}, format="json")
        self.assertEqual(pdf.status_code, 200)


class EaccOtherNumberTests(TestCase):
    """A report names the number current when it was written; the new one must find it too."""

    def setUp(self):
        from conversions.models import LrConversion

        make("EACC00001", "LR No. 11255", "Private persons (allocated to)", "Kenya Broadcasting Corporation")
        LrConversion.objects.create(old_lr_no="11255", new_lr_number="NAIROBI/BLOCK 148/1933")
        LrConversion.objects.create(old_lr_no="5/5", new_lr_number="NAIROBI/BLOCK 9/9")
        self.c = APIClient(HTTP_HOST="localhost")

    def test_search_by_new_number_finds_the_record_filed_under_the_old(self):
        for q in ("NAIROBI/BLOCK 148/1933", "11255"):
            d = self.c.get("/api/ndungu/search/", {"q": q, "source": "eacc"}).json()
            self.assertTrue(d["eacc"]["found"], q)
            self.assertEqual(d["eacc"]["matches"][0]["parcel"], "LR No. 11255", q)

    def test_certificate_by_new_number(self):
        r = self.c.post("/api/ndungu/certificate/", data={"parcel_id": "NAIROBI/BLOCK 148/1933",
                        "searched_term": "NAIROBI/BLOCK 148/1933", "source": "eacc"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Record_Found", r["Content-Disposition"])

    def test_an_unrelated_converted_parcel_stays_nil(self):
        d = self.c.get("/api/ndungu/search/", {"q": "NAIROBI/BLOCK 9/9", "source": "eacc"}).json()
        self.assertFalse(d["eacc"]["found"])


class BlockSpellingTests(TestCase):
    """"Nairobi Block" and "Nairobi/Block" are the same parcel wherever a dataset prints it."""

    def setUp(self):
        from conversions.models import LrConversion

        make("EACC00001", "Nairobi Block 5/230", "Someone")
        make("EACC00002", "NAIROBI/BLOCK 7/1", "Someone Else")
        LrConversion.objects.create(old_lr_no="1870/III/606", new_lr_number="NAIROBI/BLOCK 5/230")
        self.c = APIClient(HTTP_HOST="localhost")

    def test_either_spelling_finds_a_record_printed_either_way(self):
        for q, cid in (("Nairobi/Block 5/230", "EACC00001"), ("Nairobi Block 5/230", "EACC00001"),
                       ("NAIROBI/BLOCK 7/1", "EACC00002"), ("Nairobi Block 7/1", "EACC00002")):
            self.assertEqual(find_eacc(q)["matches"][0]["certificate_id"], cid, q)

    def test_conversion_found_by_either_spelling(self):
        from conversions.services import find_conversions

        for q in ("NAIROBI BLOCK 5/230", "Nairobi/Block 5/230"):
            self.assertEqual(find_conversions(q)["matches"][0]["old_lr_no"], "1870/III/606", q)

    def test_unrelated_block_numbers_still_find_nothing(self):
        self.assertIsNone(find_eacc("Nairobi Block 9/9"))
