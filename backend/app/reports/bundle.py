"""Bundle report generation: the four PDFs (Summarization, Kilalanin Screening, Google Search, AI Search) that make up a full screening dossier, rendered with reportlab in the shared institutional finance house style (CLAUDE.md §6)."""

from __future__ import annotations

import html
import io
import json
from datetime import datetime, timezone

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .brand import BRAND_BLUE, brand_logo

# Institutional finance palette: white page, ultra-light-grey panels, deep navy text,
# a single corporate blue accent — no cream/ink/slate, no gradients or neon accents.
WHITE = colors.HexColor("#FFFFFF")
CARD = colors.HexColor("#FFFFFF")
INK = colors.HexColor("#0A1128")
MUTED = colors.HexColor("#5b6270")
MUTE = colors.HexColor("#8890a0")
LINE = colors.HexColor("#e2e6ee")
ACCENT = colors.HexColor(BRAND_BLUE)
SOFT = colors.HexColor("#F8F9FA")

_LEVEL_COLOR = {
    "HIGH": colors.HexColor("#C82333"),
    "MEDIUM": colors.HexColor("#E0A800"), "LOW": colors.HexColor(BRAND_BLUE),
    "CLEAR": colors.HexColor("#218838"),
}
_RISK_COLOR = {"HIGH": colors.HexColor("#C82333"), "MEDIUM": colors.HexColor("#E0A800"),
               "LOW": colors.HexColor(BRAND_BLUE), "NONE": MUTE, "CLEAR": colors.HexColor("#218838")}

_DISPOSITION_LABEL = {
    "FALSE_POSITIVE": "False Positive", "TRUE_MATCH": "Confirmed True Match",
    "PARTIAL_MATCH": "Partial Match", "POTENTIAL_MATCH": "Potential Match", "ESCALATED": "Escalated",
}


def _resolution_lookup(case: dict):
    """Map a match's entity_id to its latest disposition, falling back to the
    latest case-level (bulk) disposition — display-only; does not affect §4 status."""
    disps = case.get("dispositions") or []
    by_entity: dict[str, dict] = {}
    bulk = None
    for d in disps:
        if d.get("match_entity_id"):
            by_entity[d["match_entity_id"]] = d
        else:
            bulk = d
    return lambda entity_id: by_entity.get(entity_id) or bulk


def _styles():
    s = getSampleStyleSheet()
    s.add(ParagraphStyle("Cap", parent=s["Normal"], fontSize=8, textColor=MUTE))
    s.add(ParagraphStyle("Cell", parent=s["Normal"], fontSize=8.6, leading=11.5, textColor=INK))
    s.add(ParagraphStyle("CellB", parent=s["Cell"], fontName="Helvetica-Bold"))
    s.add(ParagraphStyle("Body", parent=s["Normal"], fontSize=9.6, leading=14, textColor=MUTED))
    s.add(ParagraphStyle("Sec", parent=s["Heading3"], fontSize=10.5, textColor=INK,
                         spaceBefore=6, spaceAfter=5, leading=13))
    s.add(ParagraphStyle("Brand", parent=s["Normal"], fontSize=14, textColor=INK, leading=16))
    return s


def _page_bg(canvas, doc):
    """onPage: paint the white page + a muted footer rule with page numbers."""
    canvas.saveState()
    canvas.setFillColor(WHITE)
    canvas.rect(0, 0, doc.pagesize[0], doc.pagesize[1], stroke=0, fill=1)
    canvas.setStrokeColor(LINE)
    canvas.setLineWidth(0.6)
    canvas.line(16 * mm, 12 * mm, doc.pagesize[0] - 16 * mm, 12 * mm)
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(MUTE)
    canvas.drawString(16 * mm, 8 * mm, "KILALANIN COMPLIANCE SUITE · CONFIDENTIAL")
    canvas.drawRightString(doc.pagesize[0] - 16 * mm, 8 * mm, f"Page {doc.page}")
    canvas.restoreState()


def _doc(title: str):
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4, topMargin=16 * mm, bottomMargin=18 * mm,
        leftMargin=16 * mm, rightMargin=16 * mm, title=title,
    )
    return buf, doc


def _letterhead(styles, case: dict, doc_kind: str, accent):
    """Real Kilalanin brand mark + brand band, ruled with the report's accent colour."""
    logo = brand_logo(15 * mm)
    title_cell = [
        Paragraph("<b>KILALANIN</b> <font size=9 color='#8890a0'>COMPLIANCE SUITE</font>", styles["Brand"]),
        Paragraph(doc_kind, styles["Cap"]),
        Paragraph("<b>CONFIDENTIAL</b> — authorised compliance use only",
                  ParagraphStyle("conf", parent=styles["Cap"], textColor=colors.HexColor("#C82333"))),
    ]
    ref = Paragraph(
        f"<b>{html.escape(str(case.get('client_case_id') or '—'))}</b><br/>"
        f"<font size=7 color='#8890a0'>Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}</font>",
        ParagraphStyle("ref", parent=styles["Normal"], fontSize=11, alignment=2, textColor=INK))
    head = Table([[logo, title_cell, ref]], colWidths=[17 * mm, 106 * mm, 55 * mm])
    head.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (1, 0), (1, 0), 8),
        ("LINEBELOW", (0, 0), (-1, -1), 1.4, accent), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    return head


def _kv(styles, pairs, col=(34 * mm, 54 * mm)):
    rows = [[Paragraph(k, styles["Cap"]), Paragraph(html.escape(str(v)), styles["Cell"])] for k, v in pairs]
    t = Table(rows, colWidths=list(col))
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE),
    ]))
    return t


def _banner(styles, level: str, right_text: str):
    color = _LEVEL_COLOR.get(level, MUTED)
    b = Table([[
        Paragraph(f"<b>{level}</b>", ParagraphStyle("bl", parent=styles["Normal"], fontSize=15, textColor=WHITE)),
        Paragraph(right_text, ParagraphStyle("bd", parent=styles["Normal"], fontSize=9.4, textColor=WHITE, leading=13)),
    ]], colWidths=[34 * mm, 144 * mm])
    b.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), color), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 9), ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ("LEFTPADDING", (0, 0), (0, 0), 12), ("ROUNDEDCORNERS", [6, 6, 6, 6]),
    ]))
    return b


def _th(styles, labels, fill=INK):
    return [Paragraph(f"<b>{html.escape(h)}</b>",
                      ParagraphStyle("th", parent=styles["Cell"], textColor=WHITE)) for h in labels]


def _table_style(header_fill=INK):
    return TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), header_fill), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [CARD, SOFT]),
        ("GRID", (0, 0), (-1, -1), 0.4, LINE), ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("LEFTPADDING", (0, 0), (-1, -1), 5),
    ])


def _signoff(styles):
    out = [Paragraph("ADJUDICATION &amp; SIGN-OFF", styles["Sec"])]
    hdr = [Paragraph(f"<b>{h}</b>", styles["Cell"]) for h in ("Role", "Name", "Determination", "Signature", "Date")]
    rows = [hdr]
    for role in ("Prepared by (Analyst)", "Reviewed by (MLRO)", "Approved by (Compliance Head)"):
        rows.append([Paragraph(role, styles["Cell"])] + [Paragraph("&nbsp;", styles["Cell"]) for _ in range(4)])
    t = Table(rows, colWidths=[48 * mm, 34 * mm, 36 * mm, 34 * mm, 26 * mm],
              rowHeights=[7 * mm, 13 * mm, 13 * mm, 13 * mm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), SOFT), ("GRID", (0, 0), (-1, -1), 0.5, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("TEXTCOLOR", (0, 0), (-1, -1), INK),
    ]))
    out.append(t)
    return out


_FOOT = ("This document is produced by a compliance framework tool. It provides data and "
         "recommendations only and does not auto-clear or auto-block. Final disposition "
         "requires human analyst determination under the institution's AML/CFT policy.")


def _matches(case: dict) -> list[dict]:
    out = []
    for m in case.get("matches", []):
        m = dict(m)
        for k in ("matched_identifiers", "missing_identifiers"):
            if isinstance(m.get(k), str):
                m[k] = json.loads(m[k] or "[]")
        out.append(m)
    return out


def _render(story, buf, doc, title):
    doc.build(story, onFirstPage=_page_bg, onLaterPages=_page_bg)
    return buf.getvalue()


def build_kilalanin(case: dict, audit_rows: list[dict], styles) -> bytes:
    buf, doc = _doc(f"Kilalanin Screening — {case.get('client_case_id') or case.get('subject_name')}")
    level = case["risk_level"]
    story = [_letterhead(styles, case, "Watchlist Screening Report", _LEVEL_COLOR.get(level, MUTED)), Spacer(1, 10)]
    mode = "Exact" if float(case.get("threshold") or 0.85) >= 0.95 else "Fuzzy"
    story += [_banner(styles, level,
                      f"Composite <b>{case['risk_score']}/100</b> &nbsp;·&nbsp; {case['hit_count']} match(es) "
                      f"&nbsp;·&nbsp; Mode {mode} &nbsp;·&nbsp; Status <b>{html.escape(case['status'])}</b>"),
              Spacer(1, 12)]

    case_meta = _kv(styles, [
        ("Case ID", case.get("client_case_id") or "—"),
        ("Reference / Report ID", case.get("inquiry_ref") or "—"),
        ("Owner / Analyst", case["owner"]),
    ])
    subj_meta = _kv(styles, [
        ("Subject Name", case["subject_name"]),
        ("Subject Type", str(case["subject_type"]).title()),
        ("Hits Returned", str(case["hit_count"])),
        ("Disposition Status", case["status"]),
    ])
    grid = Table([[[Paragraph("<b>CASE PARTICULARS</b>", styles["Sec"]), case_meta],
                   [Paragraph("<b>SUBJECT PARTICULARS</b>", styles["Sec"]), subj_meta]]],
                 colWidths=[89 * mm, 89 * mm])
    grid.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (1, 0), (1, 0), 8)]))
    story += [grid, Spacer(1, 12)]

    story.append(Paragraph("WATCHLIST MATCH FINDINGS", styles["Sec"]))
    matches = _matches(case)
    resolution_for = _resolution_lookup(case)
    if not matches:
        story.append(Paragraph("No watchlist candidate returned — subject is <b>Clear</b>.", styles["Body"]))
    else:
        data = [_th(styles, ("#", "Matched Name", "List Code", "List / Program", "Match", "Missing Markers"))]
        for i, m in enumerate(matches, 1):
            code = m.get("source_list_code") or m.get("category", "")
            missing = ", ".join((m.get("missing_identifiers") or [])).replace("_", " ") or "—"
            data.append([
                Paragraph(str(i), styles["Cell"]),
                Paragraph(html.escape(m["matched_name"]), styles["CellB"]),
                Paragraph(html.escape(str(code)), styles["Cell"]),
                Paragraph(html.escape(f"{m['source']}" + (f" · {m['program']}" if m.get("program") else "")), styles["Cell"]),
                Paragraph(f"<b>{float(m['score'])*100:.1f}%</b>", styles["Cell"]),
                Paragraph(html.escape(missing), styles["Cell"]),
            ])
        mt = Table(data, colWidths=[7 * mm, 44 * mm, 30 * mm, 55 * mm, 14 * mm, 28 * mm], repeatRows=1)
        mt.setStyle(_table_style())
        story += [mt, Spacer(1, 8)]
        for i, m in enumerate(matches, 1):
            if m.get("narrative"):
                story.append(Paragraph(f"<b>[{i}] {html.escape(m['matched_name'])}:</b> {html.escape(m['narrative'])}",
                                       ParagraphStyle("n", parent=styles["Body"], leftIndent=4, spaceAfter=3)))
            d = resolution_for(m.get("entity_id"))
            if d:
                res_label = _DISPOSITION_LABEL.get(d["disposition"], d["disposition"])
                story.append(Paragraph(f"<b>[{i}] Resolution:</b> {html.escape(res_label)} — {html.escape(d['justification'])}",
                                       ParagraphStyle("res", parent=styles["Body"], leftIndent=4, spaceAfter=3, textColor=INK)))
    story.append(Spacer(1, 10))

    fp = [r for r in audit_rows if "FALSE_POSITIVE" in (r.get("action") or "") or "DISPOSITION" in (r.get("action") or "")]
    story.append(Paragraph("MANUAL ADJUDICATIONS", styles["Sec"]))
    if fp:
        data = [_th(styles, ("Seq", "Action", "Actor", "Recorded (UTC)"))]
        for r in fp:
            data.append([Paragraph(str(r["seq"]), styles["Cell"]), Paragraph(html.escape(r["action"]), styles["Cell"]),
                         Paragraph(html.escape(r["actor"]), styles["Cell"]), Paragraph(r["recorded_at"][:19], styles["Cell"])])
        t = Table(data, colWidths=[12 * mm, 60 * mm, 45 * mm, 61 * mm], repeatRows=1)
        t.setStyle(_table_style())
        story.append(t)
    else:
        story.append(Paragraph("No manual dispositions recorded for this case yet.", styles["Body"]))
    story += [Spacer(1, 12), *_signoff(styles), Spacer(1, 10), Paragraph(_FOOT, styles["Cap"])]
    return _render(story, buf, doc, "kilalanin")


def build_google(case: dict, google: dict, styles) -> bytes:
    buf, doc = _doc(f"Google Search — {case.get('client_case_id') or case.get('subject_name')}")
    results = (google or {}).get("results", [])
    confirmed = [r for r in results if r.get("disposition") == "TRUE_MATCH"]
    story = [_letterhead(styles, case, "Open-Source Web Search Report", ACCENT), Spacer(1, 10)]
    story += [_banner(styles, "LOW" if not confirmed else "MEDIUM",
                      f"Subject <b>{html.escape(case['subject_name'])}</b> &nbsp;·&nbsp; "
                      f"{len(results)} result(s) &nbsp;·&nbsp; "
                      f"<b>{len(confirmed)}</b> confirmed as adverse media"),
              Spacer(1, 12)]

    if confirmed:
        story.append(Paragraph("CONFIRMED ADVERSE MEDIA", styles["Sec"]))
        for r in confirmed:
            story.append(_result_card(styles, r, adverse=True))
        story.append(Spacer(1, 8))

    story.append(Paragraph("ALL SEARCH RESULTS", styles["Sec"]))
    if not results:
        story.append(Paragraph("No open-source results were returned for this subject.", styles["Body"]))
    for r in results:
        story.append(_result_card(styles, r, adverse=r.get("disposition") == "TRUE_MATCH"))
    story += [Spacer(1, 12), *_signoff(styles), Spacer(1, 10), Paragraph(_FOOT, styles["Cap"])]
    return _render(story, buf, doc, "google")


def _result_card(styles, r: dict, adverse: bool) -> Table:
    title = html.escape(r.get("title") or "(untitled)")
    url = html.escape(r.get("url") or "")
    dom = html.escape(r.get("domain") or r.get("source") or "")
    snip = html.escape(r.get("snippet") or "")
    tag = ("<font color='#C82333'><b>⚑ ADVERSE MEDIA</b></font> &nbsp; " if adverse else "")
    inner = [
        Paragraph(f"{tag}<a href='{url}' color='{BRAND_BLUE}'><b>{title}</b></a>",
                  ParagraphStyle("gt", parent=styles["Cell"], fontSize=9.6, leading=12.5, textColor=INK)),
        Paragraph(f"<font color='#218838'>{dom}</font>", styles["Cap"]),
        Paragraph(snip, styles["Body"]),
    ]
    if r.get("closed") and r.get("disposition"):
        res_label = _DISPOSITION_LABEL.get(r["disposition"], r["disposition"])
        inner.append(Paragraph(f"<b>Resolution:</b> {html.escape(res_label)} — {html.escape(r.get('justification') or '')}",
                               ParagraphStyle("gres", parent=styles["Cap"], textColor=INK, spaceBefore=3)))
    t = Table([[inner]], colWidths=[178 * mm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FBE9EA") if adverse else CARD),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#E6A0A6") if adverse else LINE),
        ("LEFTPADDING", (0, 0), (-1, -1), 9), ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LINEBEFORE", (0, 0), (0, -1), 2.5, colors.HexColor("#C82333") if adverse else LINE),
    ]))
    return t


def build_ai(case: dict, dossier: dict, styles) -> bytes:
    buf, doc = _doc(f"AI Search — {case.get('client_case_id') or case.get('subject_name')}")
    dossier = dossier or {}
    engine = dossier.get("engine", "offline-fallback")
    story = [_letterhead(styles, case, "AI Intelligence Brief (local llama3.1)", ACCENT), Spacer(1, 10)]
    story += [_banner(styles, case.get("risk_level", "MEDIUM"),
                      f"Subject <b>{html.escape(case['subject_name'])}</b> &nbsp;·&nbsp; Engine <b>{html.escape(engine)}</b>"),
              Spacer(1, 12)]

    story.append(Paragraph("EXECUTIVE SUMMARY", styles["Sec"]))
    story.append(Paragraph(html.escape(dossier.get("executive_summary") or "No summary available."), styles["Body"]))
    story.append(Spacer(1, 10))

    story.append(Paragraph("LOCALIZED RISK ASSESSMENT", styles["Sec"]))
    ra = dossier.get("risk_assessment") or []
    if ra:
        data = [_th(styles, ("Threat Flag", "Level", "Analyst Note"))]
        for f in ra:
            lvl = str(f.get("level", "LOW")).upper()
            data.append([
                Paragraph(html.escape(str(f.get("label", "—"))), styles["CellB"]),
                Paragraph(f"<b>{lvl}</b>", ParagraphStyle("lv", parent=styles["Cell"],
                          textColor=_RISK_COLOR.get(lvl, MUTED))),
                Paragraph(html.escape(str(f.get("note", ""))), styles["Cell"]),
            ])
        t = Table(data, colWidths=[46 * mm, 20 * mm, 112 * mm], repeatRows=1)
        t.setStyle(_table_style())
        story.append(t)
    else:
        story.append(Paragraph("No specific threat flags identified.", styles["Body"]))
    story.append(Spacer(1, 10))

    story.append(Paragraph("CORPORATE / POLITICAL ASSOCIATIONS", styles["Sec"]))
    assoc = dossier.get("associations") or []
    if assoc:
        data = [_th(styles, ("Associated Entity", "Type", "Relationship"))]
        for a in assoc:
            data.append([
                Paragraph(html.escape(str(a.get("name", "—"))), styles["CellB"]),
                Paragraph(html.escape(str(a.get("type", "—")).title()), styles["Cell"]),
                Paragraph(html.escape(str(a.get("relationship", ""))), styles["Cell"]),
            ])
        t = Table(data, colWidths=[58 * mm, 32 * mm, 88 * mm], repeatRows=1)
        t.setStyle(_table_style())
        story.append(t)
    else:
        story.append(Paragraph("No corporate or political associations were surfaced.", styles["Body"]))
    story += [Spacer(1, 12), *_signoff(styles), Spacer(1, 10),
              Paragraph("AI-generated content is advisory and may contain inaccuracies. " + _FOOT, styles["Cap"])]
    return _render(story, buf, doc, "ai")


def build_summary(case: dict, google: dict, dossier: dict, styles) -> bytes:
    buf, doc = _doc(f"Summarization — {case.get('client_case_id') or case.get('subject_name')}")
    level = case["risk_level"]
    results = (google or {}).get("results", [])
    confirmed = [r for r in results if r.get("disposition") == "TRUE_MATCH"]
    story = [_letterhead(styles, case, "Consolidated Screening Summary", _LEVEL_COLOR.get(level, MUTED)), Spacer(1, 10)]
    story += [_banner(styles, level,
                      f"Threat level <b>{level}</b> &nbsp;·&nbsp; Composite <b>{case['risk_score']}/100</b> "
                      f"&nbsp;·&nbsp; Status <b>{html.escape(case['status'])}</b>"),
              Spacer(1, 12)]

    story.append(Paragraph("SUBJECT", styles["Sec"]))
    story.append(_kv(styles, [
        ("Subject Name", case["subject_name"]),
        ("Subject Type", str(case["subject_type"]).title()),
        ("Case ID", case.get("client_case_id") or "—"),
        ("Reference / Report ID", case.get("inquiry_ref") or "—"),
        ("Owner / Analyst", case["owner"]),
    ], col=(44 * mm, 130 * mm)))
    story.append(Spacer(1, 12))

    story.append(Paragraph("THREE-CHECK DIAGNOSTIC", styles["Sec"]))
    matches = _matches(case)
    ai_flags = [f for f in (dossier or {}).get("risk_assessment", []) if str(f.get("level")).upper() in ("HIGH", "MEDIUM")]
    diag = [
        _th(styles, ("Check", "Finding", "Signal")),
        ["Kilalanin Watchlist", f"{len(matches)} candidate match(es)",
         (case["risk_level"] if matches else "CLEAR")],
        ["Google / Open Source", f"{len(results)} result(s), {len(confirmed)} confirmed adverse",
         ("MEDIUM" if confirmed else "LOW")],
        ["AI Intelligence", f"{len(ai_flags)} elevated flag(s)",
         (ai_flags[0]["level"].upper() if ai_flags else "LOW")],
    ]
    rows = [diag[0]]
    for r in diag[1:]:
        sig = str(r[2]).upper()
        rows.append([Paragraph(html.escape(r[0]), styles["CellB"]),
                     Paragraph(html.escape(r[1]), styles["Cell"]),
                     Paragraph(f"<b>{sig}</b>", ParagraphStyle("sg", parent=styles["Cell"],
                               textColor=_LEVEL_COLOR.get(sig, _RISK_COLOR.get(sig, MUTED))))])
    t = Table(rows, colWidths=[46 * mm, 100 * mm, 32 * mm], repeatRows=1)
    t.setStyle(_table_style())
    story += [t, Spacer(1, 12)]

    story.append(Paragraph("EXECUTIVE SYNOPSIS", styles["Sec"]))
    synopsis = (dossier or {}).get("executive_summary") or (
        f"Consolidated screening of {case['subject_name']} across watchlist, open-source and "
        f"AI checks returned a composite risk of {level}. Refer to the individual reports for detail.")
    story.append(Paragraph(html.escape(synopsis), styles["Body"]))
    story.append(Spacer(1, 6))
    rec = case.get("recommendation") or "Analyst review recommended to confirm or dismiss."
    story.append(Paragraph(f"<b>Recommended action:</b> {html.escape(rec)}", styles["Body"]))

    story += [Spacer(1, 14), *_signoff(styles), Spacer(1, 10), Paragraph(_FOOT, styles["Cap"])]
    return _render(story, buf, doc, "summary")


def _safe_name(name: str) -> str:
    keep = "".join(c for c in (name or "Subject") if c.isalnum() or c in " -_").strip()
    return keep or "Subject"


def build_bundle(case: dict, audit_rows: list[dict], google: dict, dossier: dict) -> dict:
    """Return {folder, zip_name, files:[{name, bytes}]} for the four-PDF dossier."""
    styles = _styles()
    subject = _safe_name(case.get("subject_name") or "Subject")
    folder = f"{subject} - Screening Result"
    files = [
        {"name": f"{subject} - Summarization.pdf",
         "bytes": build_summary(case, google, dossier, styles)},
        {"name": f"{subject} - Kilalanin Screening.pdf",
         "bytes": build_kilalanin(case, audit_rows, styles)},
        {"name": f"{subject} - Google Search.pdf",
         "bytes": build_google(case, google, styles)},
        {"name": f"{subject} - AI Search.pdf",
         "bytes": build_ai(case, dossier, styles)},
    ]
    return {"folder": folder, "zip_name": f"{folder}.zip", "files": files}
