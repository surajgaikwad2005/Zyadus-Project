"""
app_errors.py - one list of the error codes the web page can show (BMR Review + Selective search).

Every error the API sends back has a code, a short message and a hint (what to do next):

    raise AppError("SS-406")                         -> 400 {"detail": "...", "code": "SS-406", "hint": "..."}
    raise AppError("SS-408", total=12, names="...")  -> placeholders of the message filled in

AppError is an HTTPException, so "detail" stays the plain message (older page code keeps working);
install(app) adds "code" and "hint" to the JSON. Background jobs that fail use job_error() for their
status message. GET /errors lists every code (also shown in /docs).

Code groups
    UP-1xx  PDF upload               RV-2xx  BMR review            RL-3xx  rules
    SS-4xx  selective search setup   PR-5xx  parameter review + Excel export
    JOB-6xx background job failures  NET-0xx / UI-0xx  in the browser only (frontend/app.js)
"""
from fastapi import HTTPException
from fastapi.responses import JSONResponse

# code: (HTTP status, message, hint)
ERRORS = {
    # ---- PDF upload
    "UP-101": (400, "Only PDF files can be uploaded", "Choose a file that ends in .pdf."),
    "UP-102": (400, "This PDF cannot be opened", "The file may be damaged or password protected - export it again as PDF."),
    "UP-103": (404, "The uploaded PDF is no longer on the server", "Choose the PDF again in step 1."),
    "UP-104": (400, "Pages must look like 1-30 or 5,9,20-25", "Use page numbers, ranges with '-' and commas."),
    "UP-105": (400, "Pages must be between 1 and {total}", "This PDF has {total} pages."),
    # ---- BMR review
    "RV-201": (404, "Unknown review", "Open it again from Recent reviews or start a new review."),
    "RV-202": (409, "Review not finished yet ({state})", "Wait until the review is done."),
    "RV-203": (409, "This review was made with an older version", "Run the review again to clear errors."),
    "RV-204": (404, "Unknown finding", "Reload the page."),
    "RV-205": (400, "Status must be cleared, confirmed or open", "Reload the page and try again."),
    "RV-206": (400, "Choose a reason", "Pick why this error is cleared."),
    "RV-207": (400, "Write a comment for 'Other'", "Say what you saw on the page."),
    # ---- rules
    "RL-301": (400, "Rule name is required", "Give the rule a name."),
    "RL-302": (400, "Rule name max 80 characters, description max 1000", "Shorten the name or the description."),
    "RL-303": (400, "A custom rule with this name already exists", "Choose another name."),
    "RL-304": (404, "Custom rule not found", "Reload the page."),
    # ---- selective search: setup
    "SS-401": (404, "Unknown parameter list", "Choose a parameter list from the drop-down."),
    "SS-402": (404, "Unknown search", "Open it again from the start page or run a new search."),
    "SS-403": (400, "The selected parameters could not be read", "Reload the page and select the parameters again."),
    "SS-404": (400, "Choose a parameter list", "Pick one in step 2."),
    "SS-405": (400, "No parameter list is configured", "Add a reference Excel to doc_agent/templates."),
    "SS-406": (400, "Choose at least one parameter to search", "Tick a parameter in step 2 or add one."),
    "SS-407": (400, "At most 400 parameters per search", "Unselect some parameters."),
    "SS-408": (400, "Page beyond the {total} pages of the PDF: {names}", "Fix the page numbers of these parameters."),
    "SS-409": (409, "Search not finished yet", "Wait until the search is done."),
    "SS-410": (404, "The PDF of this search is no longer on the server", "Upload the PDF again and run a new search."),
    # ---- parameter review + Excel export
    "PR-501": (400, "Unknown parameter", "Reload the page."),
    "PR-502": (400, "Decision must be correct, wrong, edited or under review", "Reload the page and try again."),
    "PR-503": (400, "Type the correct value", "The edited value cannot be empty."),
    "PR-504": (400, "Page must be a number", "Type the PDF page of the value, e.g. 12."),
    "PR-505": (409, "Review every parameter before exporting - {left} not reviewed yet",
               "Mark each one Correct, Wrong, Under review or Edit it."),
    "PR-506": (409, "Critical fields cannot be accepted in bulk: {names}",
               "Open each critical field, check it on the PDF and mark it one by one."),
    "PR-507": (400, "Enter your name before reviewing",
               "Every decision is recorded with the reviewer's name (audit trail)."),
    # ---- background jobs (status message)
    "JOB-601": (500, "The review stopped with an error", "Try again; if it keeps failing, send the code to support."),
    "JOB-602": (500, "The search stopped with an error", "Try again; if it keeps failing, send the code to support."),
    "JOB-603": (500, "The whole-PDF search stopped", "The reference-page values can still be reviewed."),
    "JOB-604": (500, "Stopped - the server was restarted", "Run it again."),
    "JOB-605": (500, "Processing the PDF stopped with an error",
                "Choose the PDF again; if it keeps failing, send the code to support."),
}

# shown only by the page itself (no server answer) - listed here so /errors is the full list
CLIENT_ERRORS = {
    "NET-001": "The server cannot be reached - check that the app is running and the network is up.",
    "NET-002": "The server sent an unexpected answer - reload the page.",
    "UI-001": "No PDF uploaded yet - upload the BMR in step 1.",
    "UI-002": "Export locked - review every parameter first.",
    "UI-003": "The PDF could not be shown in the viewer.",
    "UI-004": "The PDF is still being read - the search can start once its page count is shown.",
    "UI-005": "The PDF is still being processed (OCR + search index) - the search can start once it is ready.",
}


def _fmt(text, kw):
    try:
        return text.format(**kw)
    except (KeyError, IndexError, ValueError):
        return text


class AppError(HTTPException):
    """An API error with its code: raise AppError("SS-406") or AppError("UP-105", total=12)."""

    def __init__(self, code, **kw):
        status, message, hint = ERRORS[code]
        super().__init__(status, detail=_fmt(message, kw))
        self.code, self.hint = code, _fmt(hint, kw)


def job_error(code, exc=None):
    """(code, message) of a failed background job, the technical reason after the message."""
    message = ERRORS[code][1]
    return code, message + (f" ({type(exc).__name__}: {exc})" if exc is not None else "")


def install(app):
    """Adds code + hint to AppError answers and serves the list of codes at GET /errors."""

    @app.exception_handler(AppError)
    async def _app_error(_request, exc: AppError):
        return JSONResponse(status_code=exc.status_code,
                            content={"detail": exc.detail, "code": exc.code, "hint": exc.hint})

    @app.get("/errors", tags=["Errors"])
    def error_codes():
        """Every error code the page can show, with its message and what to do."""
        out = [{"code": c, "status": s, "message": m, "hint": h} for c, (s, m, h) in ERRORS.items()]
        out += [{"code": c, "status": None, "message": m, "hint": ""} for c, m in CLIENT_ERRORS.items()]
        return out
