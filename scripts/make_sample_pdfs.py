"""Builds the synthetic sample PDFs (3 vendor quotes + 1 spec section) for Project Alpha.

The PDFs are deliberately written in three different vendor styles so that
extraction is not a single template. All content is synthetic.
Run:  python scripts/make_sample_pdfs.py
"""
from pathlib import Path

from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen import canvas

OUT = Path(__file__).resolve().parents[1] / "data" / "project_alpha" / "docs"


def write(name: str, pages: list[list[str]]):
    OUT.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(OUT / name), pagesize=LETTER)
    for lines in pages:
        y = 740
        for ln in lines:
            bold = ln.startswith("#")
            c.setFont("Helvetica-Bold" if bold else "Helvetica", 13 if bold else 10.5)
            c.drawString(60, y, ln.lstrip("# "))
            y -= 20 if bold else 15
        c.setFont("Helvetica", 8)
        c.drawString(60, 40, "SYNTHETIC SAMPLE DOCUMENT - created for the Kaya AI hackathon. Not a real offer.")
        c.showPage()
    c.save()


# ---- Vendor A: formal quote, pricing on p2, technical + exclusions on p3
write("VendorA_quote.pdf", [
    ["# Vendor A (sample) - Quotation Q-A-1187", "To: Project Alpha procurement team", "Date: 2026-11-14",
     "Subject: Low-voltage switchgear package", "Validity: 30 days"],
    ["# Pricing", "Item                                   Qty    Price (USD)",
     "LV switchgear lineup, 6 sections        1     $298,000",
     "Startup and testing                     1     $12,000",
     "Total quoted                                  $310,000"],
    ["# Technical data", "Rated voltage: 480 V, 3-phase", "Main bus rating: 4000 A",
     "Short-circuit rating (SCCR): 50 kA", "UL 1558 listed: Yes", "Warranty: 18 months",
     "Delivery: 14 weeks after approved submittals",
     "# Exclusions and clarifications", "- Freight FOB factory, by others",
     "- Offloading at site by others"],
])

# ---- Vendor B: compact one-page price, data on p2
write("VendorB_quote.pdf", [
    ["# Vendor B (sample) - Proposal 5521", "Prepared for Project Alpha", "Scope: 480V switchgear",
     "# Price schedule",
     "LV switchgear lineup, 6 sections        1     $331,000",
     "Startup and testing                     1     $9,000",
     "Freight to site                         1     $7,000",
     "Total                                         $347,000", "Freight: included (see above)"],
    ["# Equipment summary", "Voltage: 480 V", "Main bus: 4000 A", "Short-circuit rating (SCCR): 65 kA",
     "UL 1558 listed: Yes", "Warranty: 24 months", "Lead time: 13 weeks ARO",
     "# Exclusions", "- None"],
])

# ---- Vendor C: four pages, exclusion hidden on the last page
write("VendorC_quote.pdf", [
    ["# Vendor C (sample)", "Budgetary-firm quotation for Project Alpha", "Reference: VC-2211"],
    ["# Commercial",
     "LV switchgear lineup, 6 sections        1     $322,000",
     "Freight to site                         1     $6,000",
     "Total                                         $328,000", "Freight: included"],
    ["# Technical compliance", "Rated voltage: 480 V", "Main bus rating: 4000 A",
     "Short-circuit rating (SCCR): 65 kA", "UL 1558 listed: Yes", "Warranty: 24 months",
     "Delivery: 22 weeks after release"],
    ["# Terms and conditions", "Payment: 30% advance, 70% on delivery",
     "# Exclusions", "- Startup and testing not included",
     "- Spare parts not included"],
])

# ---- Spec section
write("Spec_26_23_00.pdf", [
    ["# Section 26 23 00 - Low-Voltage Switchgear (synthetic)", "Project Alpha data center",
     "# Part 2 - Products",
     "2.1.A  Switchgear shall be rated 480 V, 3-phase. [mandatory]",
     "2.1.B  Main bus shall be rated not less than 4000 A. [mandatory]",
     "2.3.B  Short-circuit current rating shall be not less than 65 kA. [mandatory]",
     "2.4.A  Switchgear shall be UL 1558 listed. [mandatory]",
     "# Part 3 - Execution",
     "3.2.C  Warranty shall be not less than 24 months. [preferred]"],
])
print("wrote", sorted(p.name for p in OUT.glob("*.pdf")))
