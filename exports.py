"""CSV / PDF report generation for the admin Reports page."""
import csv
import io
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from flask import Response
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

FONT_DIR = Path(__file__).resolve().parent / "static" / "fonts"
_FONTS_READY = False


def _register_fonts():
    global _FONTS_READY
    if _FONTS_READY:
        return
    pdfmetrics.registerFont(TTFont("DejaVu", str(FONT_DIR / "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont("DejaVu-Bold", str(FONT_DIR / "DejaVuSans-Bold.ttf")))
    pdfmetrics.registerFontFamily("DejaVu", normal="DejaVu", bold="DejaVu-Bold")
    _FONTS_READY = True


def _printable(text):
    """Replace characters the PDF font has no glyph for (e.g. Devanagari) with '?'."""
    cmap = pdfmetrics.getFont("DejaVu").face.charToGlyph
    return "".join(ch if (ord(ch) in cmap or ch in "\n\t ") else "?" for ch in str(text))


def _cell(value):
    return "" if value is None else str(value)


def as_csv(filename, headers, rows):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_cell(v) for v in row])
    # utf-8-sig so Excel opens Marathi / accented text correctly
    data = "\ufeff" + buf.getvalue()
    return Response(data, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'})


def as_pdf(filename, title, subtitle, headers, rows, library_name, col_weights=None):
    _register_fonts()
    buf = io.BytesIO()
    page = landscape(A4)
    doc = SimpleDocTemplate(buf, pagesize=page, leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=14 * mm, bottomMargin=16 * mm, title=title, author=library_name)
    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Title"], fontName="DejaVu-Bold", fontSize=18,
                        textColor=colors.HexColor("#4338ca"), alignment=0, spaceAfter=2)
    sub = ParagraphStyle("sub", parent=styles["Normal"], fontName="DejaVu", fontSize=9,
                         textColor=colors.HexColor("#6b7194"), spaceAfter=8)
    head = ParagraphStyle("head", fontName="DejaVu-Bold", fontSize=8, leading=10, textColor=colors.white)
    body = ParagraphStyle("body", fontName="DejaVu", fontSize=8, leading=10)

    data = [[Paragraph(escape(_printable(h)), head) for h in headers]]
    for row in rows:
        data.append([Paragraph(escape(_printable(_cell(v))), body) for v in row])
    if not rows:
        data.append([Paragraph("No records found.", body)] + [""] * (len(headers) - 1))

    avail = page[0] - 24 * mm
    weights = col_weights or [1] * len(headers)
    widths = [avail * w / sum(weights) for w in weights]
    table = Table(data, colWidths=widths, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#4f46e5")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4fb")]),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#d9dcf0")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))

    stamp = datetime.now().strftime("%d %b %Y, %I:%M %p")

    def footer(canvas, _doc):
        canvas.saveState()
        canvas.setFont("DejaVu", 7.5)
        canvas.setFillColor(colors.HexColor("#6b7194"))
        canvas.drawString(12 * mm, 8 * mm, _printable(f"{library_name} - generated {stamp}"))
        canvas.drawRightString(page[0] - 12 * mm, 8 * mm, f"Page {canvas.getPageNumber()}")
        canvas.restoreState()

    doc.build([Paragraph(escape(_printable(title)), h1),
               Paragraph(escape(_printable(subtitle)), sub), Spacer(1, 2), table],
              onFirstPage=footer, onLaterPages=footer)
    return Response(buf.getvalue(), mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{filename}.pdf"'})
