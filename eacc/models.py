from django.db import models


class EaccRecord(models.Model):
    """One parcel reference in one entry of an EACC / KACC annual report -- a row of
    eacc_certificates.csv (OpenLawProject/gazette_notices). The printed columns are the
    report's own words; the *_derived fields are our parsing (parcel key, county, type).

    Reference data only: it records what the Commission reported (investigation, recovery
    suit, preservation order, recovery ...), not a finding by this service. Loaded by
    `import_eacc` from data/eacc/eacc_certificates.csv.
    """

    certificate_id = models.CharField(max_length=20, unique=True)          # EACC00001
    parcel = models.CharField(max_length=500)                              # as printed in the report
    # "|KEY|KEY|" -- every normalised form a user might type (see services.parcel_keys)
    search_keys = models.TextField(blank=True)
    party = models.TextField(blank=True)                                   # preserved from / allocated to / recovered from
    institution = models.TextField(blank=True)                             # related institution / recovered for
    action = models.TextField(blank=True)                                  # action taken
    description = models.TextField(blank=True)                            # case number / summary
    report_pages = models.CharField(max_length=60, blank=True)
    value_kes = models.CharField(max_length=60, blank=True)                # as printed
    source_table = models.CharField(max_length=200, blank=True)
    reference_type = models.CharField(max_length=60, blank=True)
    notes = models.TextField(blank=True)
    report_name = models.CharField(max_length=200, db_index=True)
    # derived
    parcel_ref = models.CharField(max_length=500, blank=True)
    county = models.CharField(max_length=100, blank=True)
    action_type = models.CharField(max_length=60, blank=True)
    report_year_end = models.IntegerField(default=0, db_index=True)
    imported_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-report_year_end", "certificate_id"]

    def __str__(self):
        return f"{self.certificate_id} - {self.parcel}"
