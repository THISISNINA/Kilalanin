"""Regulator-ready report generation: renders a screening case + audit trail to PDF via reportlab, falling back to an equivalent self-contained HTML report when reportlab is unavailable."""

from __future__ import annotations

import html
import io
import json
from datetime import datetime, timezone

try:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
    )
    from .brand import BRAND_BLUE, brand_logo
    _HAVE_REPORTLAB = True
except Exception:  # noqa: BLE001
    _HAVE_REPORTLAB = False

# Institutional finance palette (CLAUDE.md §6): crimson/amber/forest-green semantic
# tones, single corporate blue accent — no cream/ink/slate, no gradients.
_LEVEL_COLOR = {
    "HIGH": "#C82333", "MEDIUM": "#E0A800",
    "LOW": BRAND_BLUE, "CLEAR": "#218838",
}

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


def _matches(case: dict) -> list[dict]:
    out = []
    for m in case.get("matches", []):
        m = dict(m)
        if isinstance(m.get("matched_identifiers"), str):
            m["matched_identifiers"] = json.loads(m["matched_identifiers"] or "[]")
        if isinstance(m.get("missing_identifiers"), str):
            m["missing_identifiers"] = json.loads(m["missing_identifiers"] or "[]")
        out.append(m)
    return out


def render_pdf(case: dict, audit_rows: list[dict]) -> tuple[bytes, str]:
    """Return (bytes, content_type). PDF if reportlab present, else HTML."""
    if _HAVE_REPORTLAB:
        return _render_reportlab(case, audit_rows), "application/pdf"
    return _render_html(case, audit_rows).encode("utf-8"), "text/html"


def _render_reportlab(case: dict, audit_rows: list[dict]) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4, topMargin=14 * mm, bottomMargin=16 * mm,
        leftMargin=16 * mm, rightMargin=16 * mm,
        title=f"Kilalanin Report {case.get('client_case_id') or case['subject_name']}",
    )
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle("Small", parent=styles["Normal"], fontSize=8, textColor=colors.HexColor("#5b6270")))
    styles.add(ParagraphStyle("Cell", parent=styles["Normal"], fontSize=8.5, leading=11))
    styles.add(ParagraphStyle("CellBold", parent=styles["Cell"], fontName="Helvetica-Bold"))
    styles.add(ParagraphStyle("SectionH", parent=styles["Heading3"], fontSize=11,
                              textColor=colors.HexColor("#0A1128"), spaceBefore=4, spaceAfter=4))
    ink, line, soft = colors.HexColor("#0A1128"), colors.HexColor("#e2e6ee"), colors.HexColor("#F8F9FA")
    level = case["risk_level"]
    level_color = colors.HexColor(_LEVEL_COLOR.get(level, "#5b6270"))
    story = []

    logo = brand_logo(16 * mm)
    title_cell = [
        Paragraph("<b>KILALANIN COMPLIANCE SUITE</b>", ParagraphStyle(
            "brand", parent=styles["Normal"], fontSize=13, textColor=ink)),
        Paragraph("Sanctions, PEP &amp; Adverse-Media Screening Report", styles["Small"]),
        Paragraph("<b>CONFIDENTIAL</b> — for authorised compliance use only", ParagraphStyle(
            "conf", parent=styles["Small"], textColor=colors.HexColor("#C82333"))),
    ]
    head = Table([[logo, title_cell,
                   Paragraph(f"<b>{case.get('client_case_id') or '—'}</b><br/>"
                             f"<font size=7 color='#5b6270'>Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}</font>",
                             ParagraphStyle("cid", parent=styles["Normal"], fontSize=11, alignment=2))]],
                  colWidths=[18 * mm, 105 * mm, 55 * mm])
    head.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (1, 0), (1, 0), 8),
        ("LINEBELOW", (0, 0), (-1, -1), 1.2, level_color), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    story += [head, Spacer(1, 10)]

    banner = Table([[
        Paragraph(f"<b>{level}</b>", ParagraphStyle("bl", parent=styles["Normal"], fontSize=15, textColor=colors.white)),
        Paragraph(f"Composite score <b>{case['risk_score']}/100</b> &nbsp;·&nbsp; "
                  f"{case['hit_count']} match(es) &nbsp;·&nbsp; "
                  f"Mode: {'Exact' if float(case['threshold']) >= 0.95 else 'Fuzzy'} &nbsp;·&nbsp; "
                  f"Status: <b>{html.escape(case['status'])}</b>",
                  ParagraphStyle("bd", parent=styles["Normal"], fontSize=9.5, textColor=colors.white)),
    ]], colWidths=[35 * mm, 143 * mm])
    banner.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), level_color), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING", (0, 0), (0, 0), 12),
    ]))
    story += [banner, Spacer(1, 12)]

    def kv_table(pairs):
        rows = [[Paragraph(k, styles["Small"]), Paragraph(html.escape(str(v)), styles["Cell"])] for k, v in pairs]
        t = Table(rows, colWidths=[32 * mm, 55 * mm])
        t.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("LINEBELOW", (0, 0), (-1, -1), 0.4, line),
        ]))
        return t

    case_meta = kv_table([
        ("Case ID", case.get("client_case_id") or "—"),
        ("Reference / Report ID", case.get("inquiry_ref") or "—"),
        ("Escalation Flagged", "Yes" if case.get("escalate") else "No"),
        ("Owner / Analyst", case["owner"]),
    ])
    subj_meta = kv_table([
        ("Subject Name", case["subject_name"]),
        ("Subject Type", case["subject_type"].title()),
        ("Screened Modules", ", ".join(case.get("modules") or []) if isinstance(case.get("modules"), list) else "—"),
        ("Hits Returned", str(case["hit_count"])),
        ("Disposition Status", case["status"]),
    ])
    grid = Table([[
        [Paragraph("<b>CASE PARTICULARS</b>", styles["SectionH"]), case_meta],
        [Paragraph("<b>SUBJECT PARTICULARS</b>", styles["SectionH"]), subj_meta],
    ]], colWidths=[89 * mm, 89 * mm])
    grid.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                              ("LEFTPADDING", (1, 0), (1, 0), 8)]))
    story += [grid, Spacer(1, 14)]

    story.append(Paragraph("MATCH FINDINGS", styles["SectionH"]))
    matches = _matches(case)
    resolution_for = _resolution_lookup(case)
    if not matches:
        story.append(Paragraph("No matches returned. Subject is Clear.", styles["Cell"]))
    else:
        hdr = [Paragraph(f"<b>{h}</b>", ParagraphStyle("th", parent=styles["Cell"], textColor=colors.white))
               for h in ("#", "Matched Name", "List Code", "List / Program", "Match", "Missing Markers")]
        data = [hdr]
        for i, m in enumerate(matches, 1):
            code = m.get("source_list_code") or m.get("category", "")
            missing = ", ".join((m.get("missing_identifiers") or [])).replace("_", " ") or "—"
            data.append([
                Paragraph(str(i), styles["Cell"]),
                Paragraph(html.escape(m["matched_name"]), styles["CellBold"]),
                Paragraph(html.escape(str(code)), styles["Cell"]),
                Paragraph(html.escape(f"{m['source']}" + (f" · {m['program']}" if m.get("program") else "")), styles["Cell"]),
                Paragraph(f"<b>{float(m['score'])*100:.1f}%</b>", styles["Cell"]),
                Paragraph(html.escape(missing), styles["Cell"]),
            ])
        mt = Table(data, colWidths=[7 * mm, 44 * mm, 30 * mm, 55 * mm, 14 * mm, 28 * mm], repeatRows=1)
        mt.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), ink), ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, soft]),
            ("GRID", (0, 0), (-1, -1), 0.4, line), ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ]))
        story += [mt, Spacer(1, 8)]
        for i, m in enumerate(matches, 1):
            if m.get("narrative"):
                story.append(Paragraph(
                    f"<b>[{i}] {html.escape(m['matched_name'])}:</b> {html.escape(m['narrative'])}",
                    ParagraphStyle("narr", parent=styles["Cell"], leftIndent=4, spaceAfter=3)))
            d = resolution_for(m.get("entity_id"))
            if d:
                res_label = _DISPOSITION_LABEL.get(d["disposition"], d["disposition"])
                story.append(Paragraph(
                    f"<b>[{i}] Resolution:</b> {html.escape(res_label)} — {html.escape(d['justification'])}",
                    ParagraphStyle("res", parent=styles["Cell"], leftIndent=4, spaceAfter=3, textColor=ink)))
    story.append(Spacer(1, 12))

    story.append(Paragraph("AUDIT TRAIL (SHA-256 HASH-CHAINED)", styles["SectionH"]))
    audit_data = [[Paragraph(f"<b>{h}</b>", ParagraphStyle("ath", parent=styles["Cell"], textColor=colors.white))
                   for h in ("Seq", "Action", "Actor", "Recorded (UTC)", "Entry hash")]]
    for r in audit_rows:
        audit_data.append([Paragraph(str(r["seq"]), styles["Cell"]),
                           Paragraph(html.escape(r["action"]), styles["Cell"]),
                           Paragraph(html.escape(r["actor"]), styles["Cell"]),
                           Paragraph(r["recorded_at"][:19], styles["Cell"]),
                           Paragraph(r["entry_hash"][:20] + "…", ParagraphStyle("hash", parent=styles["Cell"], fontName="Courier", fontSize=7))])
    at = Table(audit_data, colWidths=[10 * mm, 38 * mm, 30 * mm, 40 * mm, 60 * mm], repeatRows=1)
    at.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), ink), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, soft]),
        ("GRID", (0, 0), (-1, -1), 0.4, line), ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("LEFTPADDING", (0, 0), (-1, -1), 5),
    ]))
    story += [at, Spacer(1, 16)]

    story.append(Paragraph("ADJUDICATION &amp; SIGN-OFF", styles["SectionH"]))
    sign_hdr = ["Role", "Name", "Determination", "Signature", "Date"]
    sign_rows = [[Paragraph(f"<b>{h}</b>", styles["Cell"]) for h in sign_hdr]]
    for role in ("Prepared by (Analyst)", "Reviewed by (MLRO)", "Approved by (Compliance Head)"):
        sign_rows.append([Paragraph(role, styles["Cell"]), Paragraph("&nbsp;", styles["Cell"]),
                          Paragraph("&nbsp;", styles["Cell"]), Paragraph("&nbsp;", styles["Cell"]),
                          Paragraph("&nbsp;", styles["Cell"])])
    st = Table(sign_rows, colWidths=[46 * mm, 34 * mm, 38 * mm, 34 * mm, 26 * mm], rowHeights=[7 * mm, 12 * mm, 12 * mm, 12 * mm])
    st.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), soft), ("GRID", (0, 0), (-1, -1), 0.5, line),
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
    ]))
    story += [st, Spacer(1, 12)]

    story.append(Paragraph(
        "This report is produced by a compliance framework tool. It provides data and "
        "recommendations only and does not auto-clear or auto-block. Final disposition "
        "requires human analyst determination in line with the institution's AML/CFT policy.",
        styles["Small"]))

    doc.build(story)
    return buf.getvalue()


def _render_html(case: dict, audit_rows: list[dict]) -> str:
    level = case["risk_level"]
    color = _LEVEL_COLOR.get(level, "#5b6270")
    resolution_for = _resolution_lookup(case)
    audit = "".join(
        f"<tr><td>{r['seq']}</td><td>{html.escape(r['action'])}</td>"
        f"<td>{html.escape(r['actor'])}</td><td>{r['recorded_at'][:19]}</td>"
        f"<td class='mono'>{r['entry_hash'][:20]}…</td></tr>"
        for r in audit_rows
    )
    match_rows = ""
    narratives = ""
    for i, m in enumerate(_matches(case), 1):
        missing = ", ".join((m.get("missing_identifiers") or [])).replace("_", " ") or "—"
        code = m.get("source_list_code") or m.get("category", "")
        prog = f" · {html.escape(m['program'])}" if m.get("program") else ""
        match_rows += (
            f"<tr><td>{i}</td><td><b>{html.escape(m['matched_name'])}</b></td>"
            f"<td>{html.escape(str(code))}</td><td>{html.escape(m['source'])}{prog}</td>"
            f"<td><span class='pct'>{float(m['score'])*100:.1f}%</span></td><td>{missing}</td></tr>"
        )
        if m.get("narrative"):
            narratives += f"<p class='narr'><b>[{i}] {html.escape(m['matched_name'])}:</b> {html.escape(m['narrative'])}</p>"
        d = resolution_for(m.get("entity_id"))
        if d:
            res_label = _DISPOSITION_LABEL.get(d["disposition"], d["disposition"])
            narratives += (f"<p class='narr'><b>[{i}] Resolution:</b> {html.escape(res_label)} "
                          f"— {html.escape(d['justification'])}</p>")
    if not match_rows:
        match_rows = "<tr><td colspan='6'>No matches returned. Subject is Clear.</td></tr>"

    modules = ", ".join(case.get("modules") or []) if isinstance(case.get("modules"), list) else "—"
    signoff = "".join(
        f"<tr><td>{role}</td><td></td><td></td><td class='sig'></td><td></td></tr>"
        for role in ("Prepared by (Analyst)", "Reviewed by (MLRO)", "Approved by (Compliance Head)")
    )
    report_title = html.escape(str(case.get("client_case_id") or case["subject_name"]))
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Kilalanin Report {report_title}</title>
<style>
:root{{--ink:#0A1128;--muted:#5b6270;--line:#e2e6ee;--soft:#F8F9FA;--lvl:{color}}}
*{{box-sizing:border-box}} body{{font-family:system-ui,-apple-system,sans-serif;max-width:860px;margin:24px auto;color:var(--ink);padding:0 20px;font-size:13px;background:#FFFFFF}}
.head{{display:flex;align-items:center;gap:14px;border-bottom:3px solid var(--lvl);padding-bottom:12px}}
.logo{{width:52px;height:42px;flex:none}}
.brand{{font-size:16px;font-weight:800;letter-spacing:.3px}} .muted{{color:var(--muted);font-size:12px}}
.conf{{color:#C82333;font-weight:700;font-size:11px}} .cid{{margin-left:auto;text-align:right;font-weight:700;font-size:15px}}
.banner{{background:var(--lvl);color:#fff;border-radius:10px;padding:12px 16px;margin:16px 0;display:flex;align-items:center;gap:16px}}
.banner b.lv{{font-size:20px}} .grid2{{display:grid;grid-template-columns:1fr 1fr;gap:24px;margin:16px 0}}
h3{{font-size:12px;letter-spacing:.6px;text-transform:uppercase;color:var(--ink);border-bottom:1px solid var(--line);padding-bottom:4px;margin:18px 0 8px}}
table{{border-collapse:collapse;width:100%;font-size:12px}} td,th{{border:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}}
th{{background:var(--ink);color:#fff}} tbody tr:nth-child(even){{background:var(--soft)}}
.kv td{{border:none;border-bottom:1px solid var(--line);padding:4px 0}} .kv td.k{{color:var(--muted);width:45%}}
.pct{{background:var(--lvl);color:#fff;border-radius:5px;padding:1px 7px;font-weight:700}}
.mono{{font-family:ui-monospace,monospace;font-size:11px}} .narr{{background:var(--soft);border-left:3px solid var(--lvl);padding:6px 10px;margin:6px 0}}
.sig{{height:34px}} .signoff td{{height:34px}} .foot{{color:var(--muted);font-size:11px;margin-top:20px;border-top:1px solid var(--line);padding-top:10px}}
</style></head>
<body>
<div class="head">
  <svg class="logo" viewBox="0 0 40 32" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
    <rect width="40" height="32" rx="3" fill="#0056B3"/>
    <polygon points="16,6 4,16 16,26" fill="white"/>
    <path d="M20 7 L20 25 L23 25 L23 13 L31 25 L34 25 L34 7 L31 7 L31 19 L23 7 Z" fill="white"/>
  </svg>
  <div><div class="brand">KILALANIN COMPLIANCE SUITE</div>
    <div class="muted">Sanctions, PEP &amp; Adverse-Media Screening Report</div>
    <div class="conf">CONFIDENTIAL — for authorised compliance use only</div></div>
  <div class="cid">{html.escape(case.get('client_case_id') or '—')}
    <div class="muted">Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}</div></div>
</div>

<div class="banner"><b class="lv">{level}</b>
  <div>Composite score <b>{case['risk_score']}/100</b> · {case['hit_count']} match(es) ·
  Mode: {'Exact' if float(case['threshold']) >= 0.95 else 'Fuzzy'} · Status: <b>{html.escape(case['status'])}</b></div></div>

<div class="grid2">
  <div><h3>Case Particulars</h3><table class="kv">
    <tr><td class="k">Case ID</td><td>{html.escape(case.get('client_case_id') or '—')}</td></tr>
    <tr><td class="k">Reference / Report ID</td><td>{html.escape(case.get('inquiry_ref') or '—')}</td></tr>
    <tr><td class="k">Escalation Flagged</td><td>{'Yes' if case.get('escalate') else 'No'}</td></tr>
    <tr><td class="k">Owner / Analyst</td><td>{html.escape(case['owner'])}</td></tr>
  </table></div>
  <div><h3>Subject Particulars</h3><table class="kv">
    <tr><td class="k">Subject Name</td><td>{html.escape(case['subject_name'])}</td></tr>
    <tr><td class="k">Subject Type</td><td>{html.escape(case['subject_type'].title())}</td></tr>
    <tr><td class="k">Screened Modules</td><td>{html.escape(modules)}</td></tr>
    <tr><td class="k">Hits Returned</td><td>{case['hit_count']}</td></tr>
    <tr><td class="k">Disposition Status</td><td>{html.escape(case['status'])}</td></tr>
  </table></div>
</div>

<h3>Match Findings</h3>
<table><tr><th>#</th><th>Matched Name</th><th>List Code</th><th>List / Program</th><th>Match</th><th>Missing Markers</th></tr>{match_rows}</table>
{narratives}

<h3>Audit Trail (SHA-256 hash-chained)</h3>
<table><tr><th>Seq</th><th>Action</th><th>Actor</th><th>Recorded (UTC)</th><th>Entry hash</th></tr>{audit}</table>

<h3>Adjudication &amp; Sign-off</h3>
<table class="signoff"><tr><th>Role</th><th>Name</th><th>Determination</th><th>Signature</th><th>Date</th></tr>{signoff}</table>

<p class="foot">This report is produced by a compliance framework tool. It provides data and recommendations
only and does not auto-clear or auto-block. Final disposition requires human analyst determination
in line with the institution's AML/CFT policy.</p>
</body></html>"""
