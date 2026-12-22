"""Four synthetic statement layouts. Provider names appear as plain text only: no logos, no real branding."""

import io
from datetime import date

from reportlab import rl_config
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from wia.schema import Statement

rl_config.invariant = 1  # no timestamps or random ids in the PDF, so output is reproducible

_ss = getSampleStyleSheet()
H, P, SMALL = _ss["Heading2"], _ss["Normal"], _ss["BodyText"]
NL_MONTHS = ["jan", "feb", "mrt", "apr", "mei", "jun", "jul", "aug", "sep", "okt", "nov", "dec"]
EN_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def num(x: float, style: str, dp: int = 2) -> str:
    s = f"{x:,.{dp}f}"
    return s.replace(",", "_").replace(".", ",").replace("_", ".") if style == "nl" else s


def dt(d: date, style: str) -> str:
    return {
        "dash": f"{d:%d-%m-%Y}",
        "iso": d.isoformat(),
        "nl": f"{d.day} {NL_MONTHS[d.month - 1]} {d.year}",
        "en": f"{d.day} {EN_MONTHS[d.month - 1]} {d.year}",
    }[style]


def _table(rows, col_widths=None, align_right_from=1):
    t = Table(rows, colWidths=col_widths, repeatRows=1)
    t.setStyle(
        TableStyle(
            [
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.black),
                ("ALIGN", (align_right_from, 1), (-1, -1), "RIGHT"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f2f2f2")]),
            ]
        )
    )
    return t


def _footer(c, doc):
    c.saveState()
    c.setFont("Helvetica", 7)
    c.drawString(15 * mm, 10 * mm, "SYNTHETIC TEST DATA - not a real document")
    c.drawRightString(195 * mm, 10 * mm, f"{doc.page}")
    c.restoreState()


def _build(flow) -> bytes:
    buf = io.BytesIO()
    SimpleDocTemplate(
        buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm, bottomMargin=18 * mm
    ).build(flow, onFirstPage=_footer, onLaterPages=_footer)
    return buf.getvalue()


def _fx_rows(extra, style):
    return [Paragraph(f"FX {c}/EUR: {num(r, style, 4)}", SMALL) for c, r in sorted(extra["fx"].items()) if c != "EUR"]


def degiro_portfolio(s: Statement, extra: dict) -> bytes:
    """English labels, EN numbers, dash dates. Positions first, then summary."""
    st = "en"
    multi = len(extra["fx"]) > 1
    head = ["Product", "ISIN", "Qty", "Price", "Ccy", "Value"] + (["Value EUR"] if multi else [])
    rows = [head]
    for h in s.holdings:
        r = [
            h.name,
            h.isin,
            num(h.quantity, st, extra["qty_dp"][h.isin]),
            num(h.price, st),
            h.currency,
            num(h.value, st),
        ]
        if multi:
            r.append(num(h.value * extra["fx"][h.currency], st))
        rows.append(r)
    flow = [
        Paragraph("DEGIRO", H),
        Paragraph("Portfolio overview", P),
        Paragraph(f"Account {s.account_id} &nbsp; Period {dt(s.period_start, 'dash')} - {dt(s.period_end, 'dash')}", P),
        Spacer(1, 6 * mm),
        _table(rows, align_right_from=2),
        Spacer(1, 6 * mm),
        *_fx_rows(extra, st),
        Paragraph(f"Cash balance (EUR): {num(s.cash, st)}", P),
        Paragraph(f"Fees this period (EUR): {num(s.fees, st)}", P),
    ]
    if s.total is not None:
        flow.append(Paragraph(f"<b>Total portfolio value (EUR): {num(s.total, st)}</b>", P))
    return _build(flow)


def degiro_account(s: Statement, extra: dict) -> bytes:
    """Dutch labels, NL numbers, long NL dates. Cash movements first, positions at the end."""
    st = "nl"
    mv = [["Datum", "Omschrijving", "Bedrag EUR"]]
    for d, desc, amt in extra["movements"]:
        mv.append([dt(d, "dash"), desc, num(amt, st)])
    pos = [["ISIN", "Product", "Aantal", "Koers", "Valuta", "Waarde"]]
    for h in s.holdings:
        pos.append(
            [
                h.isin,
                h.name,
                num(h.quantity, st, extra["qty_dp"][h.isin]),
                num(h.price, st),
                h.currency,
                num(h.value, st),
            ]
        )
    flow = [
        Paragraph("DEGIRO", H),
        Paragraph("Rekeningoverzicht", P),
        Paragraph(f"Rekening: {s.account_id}", P),
        Paragraph(f"Periode: {dt(s.period_start, 'nl')} t/m {dt(s.period_end, 'nl')}", P),
        Spacer(1, 6 * mm),
        Paragraph("Kasmutaties", P),
        _table(mv, col_widths=[25 * mm, 115 * mm, 35 * mm], align_right_from=2),
        Spacer(1, 4 * mm),
        Paragraph(f"Totaal transactiekosten: {num(s.fees, st)}", P),
        Paragraph(f"Eindsaldo geldrekening: {num(s.cash, st)}", P),
        Spacer(1, 6 * mm),
        Paragraph("Posities per einde periode", P),
        _table(pos, align_right_from=2),
        *_fx_rows(extra, st),
    ]
    if s.total is not None:
        flow.append(Paragraph(f"<b>Totale waarde rekening: EUR {num(s.total, st)}</b>", P))
    return _build(flow)


def ing_current(s: Statement, extra: dict) -> bytes:
    """Bank statement: Dutch labels, NL numbers, ISO dates, transactions with debit/credit columns."""
    st = "nl"
    rows = [["Datum", "Omschrijving", "Af", "Bij"]]
    for d, desc, amt in extra["movements"]:
        rows.append([d.isoformat(), desc, num(-amt, st) if amt < 0 else "", num(amt, st) if amt >= 0 else ""])
    flow = [
        Paragraph("ING", H),
        Paragraph("Afschrift betaalrekening", P),
        Paragraph(f"IBAN {s.account_id}", P),
        Paragraph(f"{dt(s.period_start, 'iso')} tot en met {dt(s.period_end, 'iso')}", P),
        Spacer(1, 6 * mm),
        Paragraph(f"Beginsaldo: {num(extra['opening'], st)}", P),
        _table(rows, col_widths=[25 * mm, 110 * mm, 22 * mm, 22 * mm], align_right_from=2),
        Spacer(1, 4 * mm),
        Paragraph(f"Waarvan kosten: {num(s.fees, st)}", P),
    ]
    # Missing-total variant drops the closing balance: cash must be derived from opening + movements.
    if s.total is not None:
        flow.append(Paragraph(f"<b>Eindsaldo: {num(s.cash, st)}</b>", P))
    return _build(flow)


def ing_beleggen(s: Statement, extra: dict) -> bytes:
    """Investment statement: summary box first, then positions; NL labels, EN numbers, long EN dates."""
    st = "en"
    summary = [["Overzicht", ""], ["Geldsaldo", num(s.cash, st)], ["Kosten", num(s.fees, st)]]
    if s.total is not None:
        summary.append(["Totale waarde", num(s.total, st)])
    rows = [["Fonds / aandeel", "ISIN", "Stuks", "Koers", "Valuta", "Waarde"]]
    for h in s.holdings:
        rows.append(
            [
                h.name,
                h.isin,
                num(h.quantity, st, extra["qty_dp"][h.isin]),
                num(h.price, st),
                h.currency,
                num(h.value, st),
            ]
        )
    flow = [
        Paragraph("ING", H),
        Paragraph("Beleggingsoverzicht", P),
        Paragraph(f"Beleggingsrekening {s.account_id}", P),
        Paragraph(f"Periode {dt(s.period_start, 'en')} - {dt(s.period_end, 'en')} (bedragen in EUR)", P),
        Spacer(1, 6 * mm),
        _table(summary, col_widths=[50 * mm, 35 * mm]),
        Spacer(1, 6 * mm),
        _table(rows, align_right_from=2),
        *_fx_rows(extra, st),
    ]
    return _build(flow)


LAYOUTS = {
    "degiro_portfolio": degiro_portfolio,
    "degiro_account": degiro_account,
    "ing_current": ing_current,
    "ing_beleggen": ing_beleggen,
}
