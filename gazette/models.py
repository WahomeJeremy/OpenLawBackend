from django.db import models


class GazetteNotice(models.Model):
    """One parcel named in a land-related Kenya Gazette notice -- a row of the
    per-issue CSVs produced from the printed Gazette (one row per parcel, so a
    notice covering two parcels is two rows).

    Reference data only: it records that a notice was published, not that the
    land is encumbered. Loaded by `import_gazette` from data/gazette/*.csv.
    """

    parcel = models.CharField(max_length=500)
    # "|KEY|KEY|" -- every normalised form a user might type for this parcel
    # (see services.parcel_keys); matched with a delimited `contains`.
    search_keys = models.TextField(blank=True)
    proprietor = models.TextField(blank=True)
    particulars = models.TextField(blank=True)
    description = models.TextField(blank=True)
    nature = models.TextField(blank=True)
    court_order = models.BooleanField(default=False)
    court_ref = models.TextField(blank=True)
    officer = models.CharField(max_length=300, blank=True)
    location = models.CharField(max_length=300, blank=True)
    notice_date = models.CharField(max_length=100, blank=True)
    issue = models.CharField(max_length=60, db_index=True)           # "Vol. CXXVIII—No. 194"
    notice_no = models.CharField(max_length=40, blank=True)          # "17572 of 2026"
    notice_number = models.IntegerField(default=0, db_index=True)    # 17572
    notice_year = models.IntegerField(default=0)
    pages = models.CharField(max_length=30, blank=True)              # page(s) in the issue
    printed_pages = models.CharField(max_length=30, blank=True)      # page number(s) printed on the page
    county = models.CharField(max_length=100, blank=True)
    place = models.CharField(max_length=100, blank=True)
    category = models.CharField(max_length=100, blank=True)
    objection_days = models.IntegerField(null=True, blank=True)
    area = models.CharField(max_length=100, blank=True)
    revokes = models.CharField(max_length=100, blank=True)
    office_ref = models.CharField(max_length=40, blank=True)
    source_file = models.CharField(max_length=200, blank=True)
    imported_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-notice_year", "-notice_number", "id"]

    def __str__(self):
        return f"{self.notice_no} - {self.parcel}"
