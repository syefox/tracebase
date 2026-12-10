"""Test corpus helpers: a tiny dependency-free PDF writer + sample Markdown."""

from collections.abc import Sequence


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(pages: Sequence[Sequence[str]], title: str | None = None) -> bytes:
    """Build a valid multi-page PDF whose text pypdf can extract (one line per entry)."""
    objects: list[bytes] = []
    n_pages = len(pages)
    page_ids = [4 + i * 2 for i in range(n_pages)]
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, lines in enumerate(pages):
        content_id = page_ids[i] + 1
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>".encode()
        )
        ops = ["BT", "/F1 11 Tf", "14 TL", "72 740 Td"]
        for line in lines:
            ops.append(f"({_escape(line)}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
    info_id = None
    if title:
        objects.append(f"<< /Title ({_escape(title)}) >>".encode())
        info_id = len(objects)

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for num, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{num} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    trailer = f"<< /Size {len(objects) + 1} /Root 1 0 R"
    if info_id:
        trailer += f" /Info {info_id} 0 R"
    out += f"trailer\n{trailer} >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


HANDBOOK_MD = """# Orion Employee Handbook

<!-- page: 1 -->
## Working Hours

Core collaboration hours at Orion run from 10:00 to 15:00 local time.
Employees may choose their start time between 07:00 and 10:00.

<!-- page: 2 -->
## Paid Leave

Full-time employees accrue 25 days of paid annual leave per calendar year.
Unused leave of up to 5 days may be carried over into the first quarter of the next year.

## Parental Leave

Primary caregivers receive 20 weeks of fully paid parental leave.

<!-- page: 3 -->
## Equipment

Every engineer receives a laptop refresh every 36 months.
Lost equipment must be reported to the IT service desk within 24 hours.
"""

PDF_PAGES = [
    [
        "MASTER SERVICES AGREEMENT",
        "This agreement is between Northwind Logistics and Contoso Analytics.",
        "The effective date of this agreement is March 1, 2026.",
    ],
    [
        "PAYMENT TERMS",
        "Invoices are payable within 45 days of receipt.",
        "Late payments accrue interest at 1.5 percent per month.",
        "The total contract value is USD 240,000.",
    ],
]
