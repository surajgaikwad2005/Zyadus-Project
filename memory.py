"""What is carried from page to page while the BMR is reviewed in page order."""
from collections import Counter, defaultdict


class Memory:
    def __init__(self, total_pages, partial):
        self.total_pages = total_pages
        self.partial = partial                 # only some pages processed -> whole-record checks are limited
        self.batch_ref = None                  # batch no. confirmed from an earlier page header         (P1)
        self.batches = []                      # (unused) kept for old callers                           (P1)
        self.page_labels = []                  # (page_x, page_y, pdf page)                         (P15)
        self.unlabeled = []                    # pdf pages with no readable 'Page X of Y'          (P15)
        self.current_stage = None              # stage carried to pages that do not name one
        self.stage_dates = defaultdict(list)   # stage -> [(date, pdf page)] of activities          (P10, P9)
        self.last_step = None                  # (datetime, pdf page, step name, has time) latest step  (P14)
        self.step_dates = []                   # accepted step dates (misread guard reference)     (P14)
        self.step_seq = []                     # (pdf page, date, step name, step) of BMR process pages (P14)
        self.page_dates = {}                   # pdf page -> other dates written on it (sign boxes)  (P14)
        self.lot_steps = {}                    # (pdf page, lot) -> latest step of that lot           (P14)
        self.mfg = None                        # {value, full, page, bbox, raw}: batch mfg date      (P4)
        self.mixing = None                     # {date, page, step, bbox}: first step mixing materials (P4)
        self.mixing_gran = None                # same, first one in the Granulation stage              (P4)
        self.completion = None                 # {date, page, bbox} of the batch completion date      (P3)
        self.completion_field = False          # a 'Date of Completion' field was seen on some page    (P3)
        self.bmr_pages = []                    # (header x, y, pdf page, bmr no., footer x, y, low conf) (P15)
        self.seq_last = {}                     # lot -> (last end datetime, page, step) in BMR order    (P14)
        self.seq_day = {}                      # lot -> last known activity date                       (P14)
        self.equip_steps = []                  # BMR equipment steps (ID, start/end, speed, time, page)  (P11)
        self.saw_page1 = False                 # BMR 'Page 1 of Y' / product info page is in this PDF  (P3)
        self.last_review = []                  # (date, page, label, bbox, {bmr, bmr_no, y}) review dates, last BMR page (P3)
        self.commencement = None               # (date, pdf page) of the batch commencement date      (P3)
        self.activity_dates = []               # (date, pdf page, what) of process steps / Done by     (P3)
        self.signature_logs = []               # (pdf page, title, has activity column)             (P5)
        self.lc_status = {}                    # annexure no. -> Ok / NA status cells since its summary (P16)
        self.printouts = []                    # parsed equipment reports (batch / alarm)           (P11)
        self.bmr_readings = []                 # (pdf page, reading dict) of BMR pages              (P11)
        self.page_texts = {}                   # pdf page -> OCR text + page type                   (P12, S8)
        self.page_stage = {}                   # pdf page -> stage                                  (P9)
        self.releases = []                     # stage reviews / releases found                     (P9)
        self.review_sheet_claims = []          # (stage, pdf page) where review sheet is "Attached" (P9)
        self.checked = Counter()               # rule id -> times the rule could be evaluated
        self.dropped = []                      # findings explained as handwriting misreads etc.
        self.attendance = None                 # AttendanceRegister loaded from input/ (RM-03); None = not configured
        self.annexures_found = {}              # annex_no -> {pages, stage, type, section, batch, product_code, batch_size, product_name}  (P17)
        self.annex_pages = []                 # (annexure no., pdf page, {batch no.: who read it}, title) of every annexure page  (P17)
        self.annex_reads = {}                 # pdf page -> batch numbers of an annexure page, as step3_store/to_others.batches gives them  (P17)
        self.annex_campaigns = []             # (annexure no., pdf page, [batch nos. of 'Campaign Batch Nos.'], title)  (P17)
        self.bmr_annex_refs = []              # (sop_no/KW:keyword, stage, pdf_page) refs in BMR steps   (P17)
        self.product_code = None               # product code from BMR page 1 (e.g. "3018610")           (P17)
        self.batch_size = None                 # batch size in kg, normalised (e.g. "148")                (P17)
        self.product_name = None               # generic product name from BMR page 1                     (P17)

    def mark(self, rule_id):
        """The rule had data to work on (so PASS is meaningful)."""
        self.checked[rule_id] += 1
