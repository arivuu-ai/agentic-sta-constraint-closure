"""Build docs/explainer/agentic-sta-explainer.pdf: a from-the-basics explainer of the project.
Numbers are taken from the scored blind runs (build/score-*.json, work/*/signoff) as of 21 December 2026, after the audit of that day.
Run: python3 docs/explainer/build_explainer.py"""
from pathlib import Path

from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (CondPageBreak, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

OUT = Path(__file__).with_name("agentic-sta-explainer.pdf")
F = "/usr/share/fonts/truetype/dejavu/"
pdfmetrics.registerFont(TTFont("Sans", F + "DejaVuSans.ttf"))
pdfmetrics.registerFont(TTFont("Sans-B", F + "DejaVuSans-Bold.ttf"))
pdfmetrics.registerFont(TTFont("Sans-I", F + "DejaVuSans-Oblique.ttf"))
pdfmetrics.registerFont(TTFont("Sans-BI", F + "DejaVuSans-BoldOblique.ttf"))
pdfmetrics.registerFont(TTFont("Mono", F + "DejaVuSansMono.ttf"))
pdfmetrics.registerFontFamily("Sans", normal="Sans", bold="Sans-B", italic="Sans-I", boldItalic="Sans-BI")

INK = colors.HexColor("#1f2933")
MUTED = colors.HexColor("#52606d")
ACCENT = colors.HexColor("#1d4e89")
ACCENT_L = colors.HexColor("#e3ecf7")
GOOD = colors.HexColor("#2f7d4f")
GOOD_L = colors.HexColor("#e5f3ea")
WARN = colors.HexColor("#a35d00")
WARN_L = colors.HexColor("#fbf0dc")
BAD = colors.HexColor("#a8322d")
BAD_L = colors.HexColor("#f8e3e1")
LINE = colors.HexColor("#c5ced8")
PANEL = colors.HexColor("#f4f6f8")

W = A4[0] - 4 * cm   # text width

ss = {
    "body": ParagraphStyle("body", fontName="Sans", fontSize=9.6, leading=14.2, textColor=INK, spaceAfter=6),
    "small": ParagraphStyle("small", fontName="Sans", fontSize=8.2, leading=11.2, textColor=MUTED, spaceAfter=4),
    "cell": ParagraphStyle("cell", fontName="Sans", fontSize=8.2, leading=10.8, textColor=INK),
    "cellb": ParagraphStyle("cellb", fontName="Sans-B", fontSize=8.2, leading=10.8, textColor=colors.white),
    "h1": ParagraphStyle("h1", fontName="Sans-B", fontSize=19, leading=24, textColor=ACCENT, spaceBefore=4, spaceAfter=10),
    "h2": ParagraphStyle("h2", fontName="Sans-B", fontSize=13, leading=17, textColor=INK, spaceBefore=12, spaceAfter=6),
    "h3": ParagraphStyle("h3", fontName="Sans-B", fontSize=10.5, leading=14, textColor=ACCENT, spaceBefore=8, spaceAfter=4),
    "part": ParagraphStyle("part", fontName="Sans-B", fontSize=9, leading=12, textColor=MUTED, spaceAfter=2),
    "bullet": ParagraphStyle("bullet", fontName="Sans", fontSize=9.6, leading=14, textColor=INK, leftIndent=14,
                             bulletIndent=3, spaceAfter=3),
    "callout": ParagraphStyle("callout", fontName="Sans", fontSize=9.4, leading=13.6, textColor=INK, spaceAfter=4),
    "title": ParagraphStyle("title", fontName="Sans-B", fontSize=28, leading=34, textColor=ACCENT),
    "subtitle": ParagraphStyle("subtitle", fontName="Sans", fontSize=13, leading=18, textColor=INK),
    "caption": ParagraphStyle("caption", fontName="Sans-I", fontSize=8.2, leading=11, textColor=MUTED,
                              alignment=TA_CENTER, spaceBefore=3, spaceAfter=10),
}

story = []


def P(t, s="body"):
    story.append(Paragraph(t, ss[s]))


def B(items, s="bullet"):
    for t in items:
        story.append(Paragraph(t, ss[s], bulletText="•"))


def H1(part, t, new_page=None):
    story.append(CondPageBreak(14 * cm if (new_page if new_page is not None else bool(part)) else 9 * cm))
    if part:
        story.append(Paragraph(part.upper(), ss["part"]))
    story.append(Paragraph(t, ss["h1"]))


def H2(t):
    story.append(CondPageBreak(4 * cm))
    story.append(Paragraph(t, ss["h2"]))


def H3(t):
    story.append(CondPageBreak(3 * cm))
    story.append(Paragraph(t, ss["h3"]))


def callout(title, text, kind="info"):
    fg, bg = {"info": (ACCENT, ACCENT_L), "good": (GOOD, GOOD_L), "warn": (WARN, WARN_L), "bad": (BAD, BAD_L)}[kind]
    body = [Paragraph(f"<font color='{fg.hexval()[2:] and '#' + fg.hexval()[2:]}'><b>{title}</b></font>", ss["callout"])]
    for para in (text if isinstance(text, list) else [text]):
        body.append(Paragraph(para, ss["callout"]))
    t = Table([[body]], colWidths=[W])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), bg), ("LINEBEFORE", (0, 0), (0, -1), 3, fg),
                           ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                           ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    story.append(Spacer(1, 4))
    story.append(t)
    story.append(Spacer(1, 8))


def table(rows, widths, head=True, zebra=True, align_right=()):
    data = []
    for i, r in enumerate(rows):
        data.append([Paragraph(str(c).replace("\n", "<br/>"), ss["cellb"] if (head and i == 0) else ss["cell"]) for c in r])
    t = Table(data, colWidths=[w * W for w in widths], repeatRows=1 if head else 0)
    st = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("GRID", (0, 0), (-1, -1), 0.4, LINE),
          ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
          ("TOPPADDING", (0, 0), (-1, -1), 3.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
    if head:
        st.append(("BACKGROUND", (0, 0), (-1, 0), ACCENT))
    if zebra:
        for i in range(1 if head else 0, len(rows)):
            if i % 2 == 0:
                st.append(("BACKGROUND", (0, i), (-1, i), PANEL))
    t.setStyle(TableStyle(st))
    story.append(KeepTogether([t]) if len(rows) <= 10 else t)
    story.append(Spacer(1, 8))


def figure(d, caption):
    story.append(KeepTogether([d, Paragraph(caption, ss["caption"])]))


# ---------------------------------------------------------------- drawing helpers
def box(d, x, y, w, h, text, fill=ACCENT_L, stroke=ACCENT, size=7.6, bold=False, color=INK, dash=None):
    r = Rect(x, y, w, h, rx=4, ry=4, fillColor=fill, strokeColor=stroke, strokeWidth=0.9)
    if dash:
        r.strokeDashArray = dash
    d.add(r)
    lines = text.split("\n")
    lh = size * 1.25
    top = y + h / 2 + (len(lines) - 1) * lh / 2 - size * 0.35
    for i, ln in enumerate(lines):
        d.add(String(x + w / 2, top - i * lh, ln, fontName="Sans-B" if (bold or (i == 0 and len(lines) > 1 and bold is None)) else "Sans",
                     fontSize=size, fillColor=color, textAnchor="middle"))


def arrow(d, x1, y1, x2, y2, color=MUTED, width=1.1):
    d.add(Line(x1, y1, x2, y2, strokeColor=color, strokeWidth=width))
    import math
    a = math.atan2(y2 - y1, x2 - x1)
    s = 5
    p1 = (x2 - s * math.cos(a - 0.45), y2 - s * math.sin(a - 0.45))
    p2 = (x2 - s * math.cos(a + 0.45), y2 - s * math.sin(a + 0.45))
    d.add(Polygon([x2, y2, p1[0], p1[1], p2[0], p2[1]], fillColor=color, strokeColor=color, strokeWidth=0.5))


def label(d, x, y, t, size=7.4, color=MUTED, anchor="middle", font="Sans"):
    d.add(String(x, y, t, fontName=font, fontSize=size, fillColor=color, textAnchor=anchor))


def fig_flow():
    d = Drawing(W, 165)
    bw, bh, gap = 98, 40, (W - 4 * 98) / 3
    xs = [i * (bw + gap) for i in range(4)]
    y1, y2 = 118, 38
    row1 = ["RTL\n(Verilog source)", "Synthesis\n(Yosys)", "Gate netlist\n(standard cells)", "Placement\n(cells get a location)"]
    row2 = ["Clock tree\n+ global route", "Detailed route\n(real wires)", "Extraction +\nsignoff timing", "Tape-out\n(to the fab)"]
    for i, t in enumerate(row1):
        box(d, xs[i], y1, bw, bh, t, fill=PANEL, stroke=LINE)
        if i < 3:
            arrow(d, xs[i] + bw, y1 + bh / 2, xs[i + 1], y1 + bh / 2)
    for i, t in enumerate(row2):
        hl = i == 0
        box(d, xs[i], y2, bw, bh, t, fill=ACCENT_L if hl else PANEL, stroke=ACCENT if hl else LINE)
        if i < 3:
            arrow(d, xs[i] + bw, y2 + bh / 2, xs[i + 1], y2 + bh / 2)
    d.add(Line(xs[3] + bw / 2, y1, xs[3] + bw / 2, y1 - 20, strokeColor=MUTED, strokeWidth=1.1))
    d.add(Line(xs[3] + bw / 2, y1 - 20, xs[0] + bw / 2, y1 - 20, strokeColor=MUTED, strokeWidth=1.1))
    arrow(d, xs[0] + bw / 2, y1 - 20, xs[0] + bw / 2, y2 + bh)
    # brackets
    d.add(Rect(xs[0] - 4, y2 - 26, bw + 8, 20, fillColor=ACCENT, strokeColor=None))
    label(d, xs[0] + bw / 2, y2 - 19.5, "the loop works here", 7.6, colors.white, font="Sans-B")
    d.add(Rect(xs[1] - 4, y2 - 26, 2 * bw + gap + 8, 20, fillColor=GOOD, strokeColor=None))
    label(d, xs[1] + bw + gap / 2, y2 - 19.5, "its result is checked here (signoff step)", 7.6, colors.white, font="Sans-B")
    return d


def fig_timing():
    d = Drawing(W, 262)
    cy = 232
    box(d, 20, cy - 18, 62, 36, "Flip-flop A\n(launch)", fill=ACCENT_L, stroke=ACCENT, size=7.4)
    box(d, 150, cy - 22, 160, 44, "Logic gates + wires\n(the 'path': takes time)", fill=PANEL, stroke=LINE, size=7.4)
    box(d, 378, cy - 18, 62, 36, "Flip-flop B\n(capture)", fill=ACCENT_L, stroke=ACCENT, size=7.4)
    arrow(d, 82, cy, 150, cy)
    arrow(d, 310, cy, 378, cy)
    d.add(Line(51, cy - 18, 51, cy - 30, strokeColor=WARN, strokeWidth=1))
    d.add(Line(51, cy - 30, 409, cy - 30, strokeColor=WARN, strokeWidth=1))
    d.add(Line(409, cy - 30, 409, cy - 18, strokeColor=WARN, strokeWidth=1))
    label(d, 230, cy - 41, "the same clock reaches both flip-flops", 7.2, WARN)
    x0, x1, base = 60, 380, 92
    d.add(Line(30, base, 470, base, strokeColor=INK, strokeWidth=0.8))
    label(d, 470, base - 10, "time", 7, MUTED, "end")
    for x, t, anc in ((x0, "edge 0: A launches new data", "start"), (x1, "edge 1, one period later: B captures", "middle")):
        d.add(Line(x, base - 4, x, base + 62, strokeColor=WARN, strokeWidth=1.6))
        label(d, x - (6 if anc == "start" else 0), base + 68, t, 7.2, WARN, anc, "Sans-B")
    sw, hw = 30, 22
    d.add(Rect(x1 - sw, base, sw, 40, fillColor=BAD_L, strokeColor=BAD, strokeWidth=0.6))
    label(d, x1 - sw / 2, base + 44, "setup", 6.8, BAD, font="Sans-B")
    d.add(Rect(x1, base, hw, 40, fillColor=BAD_L, strokeColor=BAD, strokeWidth=0.6))
    label(d, x1 + hw / 2, base + 44, "hold", 6.8, BAD, font="Sans-B")
    label(d, x1 + hw + 4, base + 24, "data at B must be", 6.8, BAD, "start")
    label(d, x1 + hw + 4, base + 15, "steady in this window", 6.8, BAD, "start")
    arr = 280
    d.add(Rect(x0, base + 10, arr - x0, 14, fillColor=ACCENT_L, strokeColor=ACCENT, strokeWidth=0.6))
    label(d, (x0 + arr) / 2, base + 14, "data travels through the path (arrival time)", 7, ACCENT)
    arrow(d, arr, base - 14, x1 - sw, base - 14, color=GOOD)
    arrow(d, x1 - sw, base - 14, arr, base - 14, color=GOOD)
    label(d, (arr + x1 - sw) / 2, base - 26, "setup slack", 7.4, GOOD, font="Sans-B")
    label(d, (arr + x1 - sw) / 2, base - 36, "= required − arrival", 7, GOOD)
    label(d, 30, 30, "Setup: new data must arrive before the capture edge, minus the setup window, or B stores garbage.",
          7.6, INK, anchor="start")
    label(d, 30, 17, "Hold: data launched on edge 1 must not race through so fast that it changes B's input inside the hold window.",
          7.6, INK, anchor="start")
    label(d, 30, 4, "Setup failures get worse when the clock is faster; hold failures do not depend on the clock period at all.",
          7.6, INK, anchor="start")
    return d


def fig_bins():
    d = Drawing(W, 205)
    box(d, 0, 82, 104, 50, "A failing path\nin the timing report", fill=PANEL, stroke=LINE, size=7.8)
    rows = [
        (152, GOOD_L, GOOD, "1. The constraint is wrong", "The path is fine; the timing question was asked wrongly.",
         "Fix the constraint. Needs proof; a person approves."),
        (100, ACCENT_L, ACCENT, "2. Real, and an ECO can fix it", "The path really is too slow (or too fast), but a small change helps.",
         "Resize, buffer or add delay, through acceptance gates."),
        (48, WARN_L, WARN, "3. Real, and it needs an RTL change", "Too much logic for one clock cycle. No small fix closes it.",
         "Report it to the designers: 'not closable by ECO'."),
    ]
    for y, bg, fg, t, why, act in rows:
        d.add(Rect(150, y, W - 150, 46, rx=4, ry=4, fillColor=bg, strokeColor=fg, strokeWidth=0.9))
        label(d, 160, y + 32, t, 8.4, fg, "start", "Sans-B")
        label(d, 160, y + 19, why, 7.4, INK, "start")
        label(d, 160, y + 7, "→ " + act, 7.4, INK, "start", "Sans-B")
        arrow(d, 104, 107, 150, y + 23)
    d.add(Rect(150, 0, W - 150, 40, rx=4, ry=4, fillColor=BAD_L, strokeColor=BAD, strokeWidth=0.9))
    label(d, 160, 26, "Hidden case: no failure is shown at all", 8.4, BAD, "start", "Sans-B")
    label(d, 160, 15, "A wrong exception stops the tool checking a real failing path: the report is green, and wrong.", 7.2, INK, "start")
    label(d, 160, 3, "→ Flag the exception; measure the path it hides.", 7.4, INK, "start", "Sans-B")
    return d


def elbow(d, xa, ya, xb, yb, color=MUTED):
    xm = xb - 8
    d.add(Line(xa, ya, xm, ya, strokeColor=color, strokeWidth=1.1))
    d.add(Line(xm, ya, xm, yb, strokeColor=color, strokeWidth=1.1))
    arrow(d, xm, yb, xb, yb, color)


def fig_lanes():
    d = Drawing(W, 252)
    lw = 70
    lanes = [("Agent", "(judgement)", 172, ACCENT_L), ("sta-loop tool", "(measures,\nenforces)", 88, PANEL), ("Person", "(decides)", 4, GOOD_L)]
    for name, sub, y, bg in lanes:
        d.add(Rect(0, y, W, 76, fillColor=bg, strokeColor=LINE, strokeWidth=0.5))
        label(d, lw / 2, y + 46, name, 7.8, INK, "middle", "Sans-B")
        for i, ln in enumerate(sub.split("\n")):
            label(d, lw / 2, y + 35 - i * 9, ln, 7, MUTED)
    cw = (W - lw) / 6
    bw = cw - 16
    cx = lambda i: lw + i * cw + 12
    ys = {2: 182, 1: 98, 0: 14}
    items = [(0, 1, "init: copy the\nscenario, time\nboth corners"), (1, 1, "clusters, path,\ndrv: group and\nshow failures"),
             (2, 1, "whatif,\nprove-mcp,\ncheck-reset-sync"), (3, 1, "propose-sdc\n(needs proof);\neco (7 gates)"),
             (4, 1, "signoff: route,\nextract,\nre-time"), (5, 1, "ledger checks\nfindings;\nreport"),
             (1, 2, "read paths\nand RTL"), (2, 2, "hypothesis\nper cluster"), (3, 2, "choose:\npropose, patch\nor report"),
             (5, 2, "record\nfindings with\nevidence"), (5, 0, "approve\nproposals;\nconfirm findings")]
    pos = {}
    for col, lane, t in items:
        stroke = {2: ACCENT, 1: MUTED, 0: GOOD}[lane]
        box(d, cx(col), ys[lane], bw, 56, t, fill=colors.white, stroke=stroke, size=6.6)
        pos[(col, lane)] = (cx(col), ys[lane])
    seq = [(0, 1), (1, 1), (1, 2), (2, 2), (2, 1), (3, 2), (3, 1), (4, 1), (5, 2), (5, 1), (5, 0)]
    for a, b in zip(seq, seq[1:]):
        (xa, ya), (xb, yb) = pos[a], pos[b]
        if a[0] == b[0]:
            if ya > yb:
                arrow(d, xa + bw / 2, ya, xb + bw / 2, yb + 56)
            else:
                arrow(d, xa + bw / 2, ya + 56, xb + bw / 2, yb)
        elif a[1] == b[1]:
            arrow(d, xa + bw, ya + 28, xb, yb + 28)
        else:
            elbow(d, xa + bw, ya + 28, xb, yb + 28)
    return d


def fig_gates():
    d = Drawing(W, 150)
    steps = [("Patch\nfrom the agent", PANEL, LINE), ("Pre-checks\nnames exist, no clock\nnet, same function,\nconstraint-bug rule", PANEL, LINE),
             ("Place + route\nthe change\n(design-rule check\ninside the run)", PANEL, LINE), ("Time it\nOpenSTA, slow and\nfast corner, several\nviews", PANEL, LINE),
             ("Seven gates\nALL must pass", ACCENT_L, ACCENT)]
    bw = 82
    gap = (W - 5 * bw) / 4
    X = [i * (bw + gap) for i in range(5)]
    for i, (t, f, s_) in enumerate(steps):
        box(d, X[i], 80, bw, 64, t, fill=f, stroke=s_, size=6.9, bold=None)
        if i < 4:
            arrow(d, X[i] + bw, 112, X[i + 1], 112)
    box(d, X[4] + 22, 8, bw - 22, 44, "Pass: keep it\n(1 point\nof 24)", fill=GOOD_L, stroke=GOOD, size=7, bold=None)
    arrow(d, X[4] + 22 + (bw - 22) / 2, 80, X[4] + 22 + (bw - 22) / 2, 52, GOOD)
    rx, rw = X[2], X[3] + bw - X[2]
    box(d, rx, 8, rw, 44, "Fail: retry without the operations\nlinked to the failure, through ALL gates\n(max 3 times); else discard (2 points)",
        fill=WARN_L, stroke=WARN, size=6.9, bold=None)
    elbow_x = X[4] + 9
    d.add(Line(elbow_x, 80, elbow_x, 30, strokeColor=WARN, strokeWidth=1.1))
    arrow(d, elbow_x, 30, rx + rw, 30, WARN)
    arrow(d, X[2] + bw / 2, 52, X[2] + bw / 2, 80, WARN)
    label(d, 0, 44, "A rejected patch never changes the design.", 7.0, MUTED, "start")
    label(d, 0, 32, "A patch refused before it runs costs nothing.", 7.0, MUTED, "start")
    label(d, 0, 20, "After 5 rejections in a row, eco stops.", 7.0, MUTED, "start")
    return d


def fig_bench():
    d = Drawing(W, 215)
    box(d, 0, 150, 90, 44, "Golden design\n(known clean)", fill=GOOD_L, stroke=GOOD, size=7.4, bold=None)
    box(d, 120, 150, 100, 44, "Fault generator\nseeds 0–3 faults", fill=PANEL, stroke=LINE, size=7.4, bold=None)
    arrow(d, 90, 172, 120, 172)
    box(d, 250, 172, 110, 34, "Scenario: netlist,\nconstraints, intent", fill=ACCENT_L, stroke=ACCENT, size=7.2, bold=None)
    box(d, 250, 128, 110, 34, "Answer key\n(hidden from agent)", fill=BAD_L, stroke=BAD, size=7.2, bold=None, dash=(3, 2))
    arrow(d, 220, 180, 250, 189)
    arrow(d, 220, 164, 250, 145)
    box(d, 120, 62, 130, 46, "Fresh agent + sta-loop\n(blind: sees only its\nscenario, RTL, procedure)", fill=ACCENT_L, stroke=ACCENT, size=7.0, bold=None)
    box(d, 290, 62, 100, 46, "OpenROAD repair\n(the tool's own fix,\nconstraints as given)", fill=PANEL, stroke=LINE, size=7.0, bold=None)
    arrow(d, 290, 172, 185, 108)
    arrow(d, 320, 172, 340, 108)
    box(d, 0, 0, 105, 40, "Scorer\nfindings vs answer key", fill=colors.white, stroke=INK, size=7.0, bold=None)
    box(d, 120, 0, 105, 40, "Audit\nevery tool call vs\nthe reading rules", fill=colors.white, stroke=INK, size=7.0, bold=None)
    box(d, 245, 0, W - 245, 40, "Signoff of both results\ndetailed route + extraction + fresh timing", fill=colors.white, stroke=INK, size=7.0, bold=None)
    arrow(d, 160, 62, 60, 40)
    arrow(d, 185, 62, 172, 40)
    arrow(d, 220, 62, 300, 40)
    arrow(d, 340, 62, 340, 40)
    arrow(d, 305, 128, 70, 40, BAD)
    return d


# ---------------------------------------------------------------- page furniture
def on_page(c, doc):
    c.saveState()
    if doc.page > 1:
        c.setFont("Sans", 7.5)
        c.setFillColor(MUTED)
        c.drawString(2 * cm, 1.2 * cm, "Agentic STA triage and constraint closure — explainer")
        c.drawRightString(A4[0] - 2 * cm, 1.2 * cm, str(doc.page))
        c.setStrokeColor(LINE)
        c.line(2 * cm, 1.55 * cm, A4[0] - 2 * cm, 1.55 * cm)
    c.restoreState()


# ================================================================= CONTENT
story.append(Spacer(1, 5 * cm))
story.append(Paragraph("Agentic STA triage<br/>and constraint closure", ss["title"]))
story.append(Spacer(1, 10))
story.append(Paragraph("What the project is trying to do, from the basics: the problem, the approach, "
                       "and what the evidence shows so far", ss["subtitle"]))
story.append(Spacer(1, 1.2 * cm))
story.append(Paragraph("Proof of concept · status as of 21 December 2026, after an audit of all work so far<br/>"
                       "Tools: OpenSTA 3.2.0, OpenROAD, Yosys · Library: SkyWater Sky130 HD", ss["small"]))
story.append(Spacer(1, 5 * cm))
callout("How to read this document",
        ["Part 1 explains the chip-design ideas the rest depends on, assuming no background. "
         "Part 2 states the problem exactly. Part 3 describes the approach and Part 4 how it is tested. "
         "Part 5 walks through one real run. Part 6 gives the results, Part 7 what is not solved yet. "
         "A glossary is at the end.",
         "The numbers in this document come from recorded tool runs, scores and transcript audits of the project. An audit on "
         "21 December found several that were wrong or said more than the data does; they are corrected here, and the "
         "limits it found are stated in Parts 6 and 7."])
story.append(PageBreak())

# ---------------------------------------------------------------- essence
H1("", "The essence in one page")
P("A chip design is checked for <b>timing</b>: every signal must get from one storage element to the next within one tick "
  "of the clock, and not too early either. A program called a <b>static timing analyser</b> checks millions of such paths. "
  "But it can only check what it is told to check, through a file of <b>timing constraints</b> written by engineers.")
P("When the analyser reports failures, each failing path has one of three causes:")
B(["<b>the constraint is wrong</b> (the path is fine; the question was asked wrongly),",
   "<b>the path is really too slow, and a small local change (an ECO) can fix it</b>, or",
   "<b>the path is really too slow, and only a change to the design itself (RTL) can fix it</b>."])
P("These three look the same in a timing report. The cures are opposite. Calling a real failure a constraint problem "
  "ships a broken chip; repairing a path that was never a problem wastes area and power and still leaves it failing. "
  "Worse, a wrong constraint can <b>hide</b> a real failure so that the report looks clean.")
P("Today engineers sort this out by hand. Automatic repair tools do not sort it out at all: they trust the constraints "
  "and try to fix everything they are shown.")
callout("What this project builds",
        ["An <b>agent loop</b>: an AI agent does the judgement (reads failing paths and the design source, forms a hypothesis "
         "for each group of failures), and a deterministic tool around OpenSTA does every measurement and enforces the rules. "
         "The agent cannot type a number, cannot edit a constraint, and cannot keep a design change that fails the checks.",
         "Constraint changes are only <b>proposed</b>, and only with a proof made by the tool (a formal proof on the design "
         "source, or a structural check). A person approves them. Design changes are kept only if seven acceptance gates pass. "
         "Everything ends in an auditable report: what was fixed, what is proposed, what is still open and why.",
         "The goal is a <b>correct, auditable classification</b>, not closing timing at any price. "
         "\"Not closable by ECO\" is a valid answer."], "info")
callout("Where it stands",
        ["Six rounds of blind runs on three small designs. On 29 benchmark scenarios with seeded faults (28 distinct: two are "
         "the same fault-free scenario), each run blind twice, the agent classified all 51 faults correctly both times, with no "
         "false waivers, and the two runs of every scenario agreed. On 21 further scenarios held back until the code was "
         "final, including a third design, it classified 34 of 34 correctly (4 of the 21 later proved to be copies of known "
         "scenarios; on the 17 new ones it was 31 of 31). On 14 more with new layouts it was 20 of 20.",
         "After detailed routing the last two rounds had no route violations and fewer hold failures than OpenROAD's repair. "
         "On the processor and AES designs they left 1 to 3 violating pins against 128 to 428; on the small filter design the two "
         "are equal or one pin apart. The OpenROAD recipe compared against is a weak one (Part 6).",
         "Not yet shown: results on real industrial designs and real constraint files. The faults are synthetic and come from a "
         "pool of 26 fault instances that the agent's procedure was written around; the designs are small and open, and the "
         "third was written by the project itself. Details in Parts 6 and 7."], "warn")

# ================================================================= PART 1
H1("Part 1 · The basics", "How a chip gets from source code to silicon")
P("A digital chip starts as source code in a hardware description language such as Verilog. This is called the "
  "<b>RTL</b> (register-transfer level): it says which values are stored in registers and how new values are computed "
  "from old ones on each clock tick. Several steps turn it into a physical layout:")
B(["<b>Synthesis</b> translates the RTL into a <b>netlist</b>: a list of thousands to billions of small pre-designed "
   "<b>standard cells</b> (AND gates, flip-flops, buffers…) from a cell <b>library</b>, and the wires (<b>nets</b>) between them.",
   "<b>Placement</b> gives every cell a location on the die.",
   "<b>Clock tree synthesis</b> builds the network that delivers the clock to every flip-flop at nearly the same moment.",
   "<b>Routing</b> draws the actual metal wires. A quick <b>global route</b> first decides roughly where wires go; "
   "<b>detailed routing</b> then draws every wire exactly.",
   "<b>Extraction and signoff</b> compute the electrical properties of the finished wires and check timing one final time "
   "before the design is sent to the factory (<b>tape-out</b>)."])
figure(fig_flow(), "Figure 1. The flow. This project works on a placed, clock-tree-built, globally routed design, and checks its "
                   "own results after detailed routing.")
P("Each step can reveal problems that send the work back to an earlier step. The later a problem is found, the more "
  "expensive the loop back. Timing problems are the most common reason for these loops.")
P("This project uses three small designs: a RISC-V processor system (PicoRV32 with a reset synchroniser, a calibration "
  "block and crossings to a second clock; about 7,600 cells), an AES-128 encryption core with a register interface "
  "(about 17,000 cells), and a filter channel written for the test (an 8-tap filter, a statistics block and a second "
  "clock). All use the open SkyWater Sky130 library.", "small")

H2("Timing: setup and hold")
P("A synchronous chip works like a relay team running to a metronome. Data is held in <b>flip-flops</b>. On each clock "
  "edge every flip-flop captures the value at its input and passes it on. Between two flip-flops is a chain of logic gates "
  "and wires: a <b>timing path</b>. The signal needs time to get through it.")
figure(fig_timing(), "Figure 2. One timing path and its two checks.")
B(["<b>Setup check:</b> data launched on one clock edge must arrive at the next flip-flop before the following edge, with "
   "a little time to spare (the setup time). If the path is too slow, the chip computes wrong results at the target speed.",
   "<b>Hold check:</b> data must not arrive <i>too soon</i>. If the path is too fast, the new value overwrites the old one "
   "while it is being captured. A hold failure breaks the chip at any clock speed; it cannot be cured by running slower.",
   "<b>Slack</b> is the margin: how much earlier than required the data arrives (setup) or how much later than the limit "
   "(hold). Positive slack passes, negative slack is a <b>violation</b>.",
   "Reports summarise with <b>WNS</b> (worst negative slack: the single worst path), <b>TNS</b> (total negative slack, the sum "
   "over failing endpoints) and the number of failing <b>endpoints</b> (flip-flop inputs or outputs where paths end)."])
P("Cells are faster or slower depending on manufacturing variation, voltage and temperature. Timing is therefore checked "
  "at <b>corners</b>: setup at the slow corner (here: slow transistors, 100 °C, 1.60 V) where paths are slowest, and hold at "
  "the fast corner (fast transistors, −40 °C, 1.95 V) where they are fastest.")

H2("Static timing analysis and the constraints it depends on")
P("<b>Static timing analysis (STA)</b> checks every path in the design by adding up cell and wire delays, without simulating "
  "any input data. It is exhaustive and fast, and it is the signoff standard. This project uses the open-source analyser "
  "<b>OpenSTA</b>.")
P("STA has one fundamental weakness: <b>it only answers the questions it is asked</b>. The questions come from a "
  "<b>constraints file</b> (in the SDC format) written by engineers. It says how fast each clock runs, how much of the clock "
  "period is used outside the block, and which paths should be timed differently or not at all. If a constraint is wrong, "
  "STA gives a precise, confident and wrong answer.")
table([
    ["Constraint", "What it tells the analyser", "What goes wrong if it is wrong"],
    ["Clock period", "How long one clock tick is (e.g. 21.05 ns)", "Too short: hundreds of false failures. Too long: real failures missed."],
    ["Clock uncertainty", "A safety margin for clock jitter and skew", "Too large: false failures everywhere. Too small: no safety margin."],
    ["Input / output delay", "How much of the period is used by logic outside this block", "Wrong share: false failures on every input path, or missed ones."],
    ["Input transition", "How sharp the signal edges are at the inputs", "Affects how fast the first cells switch."],
    ["False path", "\"Do not time this path\" — e.g. an asynchronous reset that is made safe by a synchroniser circuit",
     "Missing: false failures. Wrong: a real failure is never checked."],
    ["Multicycle path", "\"This path has N clock cycles, not one\" — valid only if the logic really waits N cycles",
     "Missing: false failures. Wrong N, or on a path that does not wait: a real failure is hidden."],
    ["Clock groups", "\"These clocks are unrelated; do not time paths between them\" (such crossings must be synchronised)",
     "Missing: false failures on every crossing. Wrong: real cross-clock problems unseen."],
], [0.18, 0.42, 0.40])
callout("Why exceptions are the dangerous ones",
        "False paths and multicycle paths are called <b>timing exceptions</b>: they tell STA to stop checking something. "
        "A missing exception produces a loud false alarm. A <b>wrong</b> exception produces silence: the report is green, the "
        "path is broken, and nothing later in the flow is designed to notice.", "bad")

H2("Design rules: slew and capacitance")
P("Besides timing, every cell has electrical limits. <b>Max capacitance</b> limits how much load (wire plus the inputs it "
  "drives) one cell output may drive. <b>Max slew</b> limits how slowly a signal edge may rise or fall. A cell driving too many "
  "inputs, or a long wire, produces slow edges. Outside these limits the library's timing numbers are not valid, power "
  "rises and the signal becomes sensitive to noise. Violations are counted in <b>pins</b> (cell inputs or outputs over a "
  "limit). The designs in this project deliberately start with thousands of them: high-fanout nets are left unbuffered so "
  "that fixing them is part of the job (about 4,900 max-slew and 315 max-capacitance pins on the processor design).")

H2("Parasitics: estimated wires versus real wires")
P("Wires have resistance and capacitance, called <b>parasitics</b>, and they slow signals down. Before detailed routing "
  "they can only be <b>estimated</b> from the global route. After detailed routing they are <b>extracted</b> exactly (here "
  "with OpenRCX). The two differ: real wires are usually heavier than the estimate, and neighbouring wires couple to each "
  "other. A design that passes on the estimate can fail after extraction. This gap matters a great deal later in this "
  "document.")

H2("ECO: small changes instead of starting over")
P("An <b>engineering change order (ECO)</b> is a small, local change to a placed design, made instead of re-running "
  "synthesis and placement. This project allows five kinds:")
table([
    ["Operation", "What it does", "Typical use"],
    ["resize", "Swap a cell for a stronger or weaker version with exactly the same function", "Speed up a slow path; strengthen a weak driver"],
    ["buffer_net", "Split a net's loads into groups, each driven by a new buffer", "A net driving too many inputs (design rules, speed)"],
    ["repeater", "Put one buffer right after a driver, in front of everything it feeds", "A small net with a long wire or a weak driver"],
    ["hold_delay", "Insert delay cells in front of a flip-flop input", "Fix a hold violation (data arriving too early)"],
    ["reroute", "Remove the wires of a net and route it again; no cell changes (routed design only)", "Clear a wiring violation"],
], [0.16, 0.50, 0.34])
P("An ECO must never change what the circuit computes, must not touch the clock network, and must not make anything "
  "else worse. Checking that is most of the work.")

# ================================================================= PART 2
H1("Part 2 · The problem", "Three causes that look identical")
P("After placement, a timing report for a block can list hundreds or thousands of failing endpoints and thousands of "
  "design-rule pins. One benchmark scenario in this project starts with 276 failing setup endpoints and a worst slack of "
  "−20.6 ns on a 22.3 ns clock. The engineer's job is to find, for every group of failures, the cause — and the cure "
  "depends entirely on the cause.")
figure(fig_bins(), "Figure 3. The triage decision. The fourth, hidden case is the most dangerous because nothing is reported.")

H2("Why it is hard")
B(["<b>The symptom is the same.</b> A path failing by 5 ns because of a missing multicycle constraint and a path failing "
   "by 5 ns because it has 160 levels of logic look the same in the report.",
   "<b>The answer is in the design source, not in the timing report.</b> Whether a path may take four cycles depends on "
   "whether the RTL really only samples its result every fourth cycle. That is a property of the logic's behaviour over time.",
   "<b>Look-alikes exist.</b> A path that runs next to a genuinely multicycle path, with similar names, may itself be "
   "single-cycle. Waiving it as a multicycle hides a real bug.",
   "<b>Some constraints are not the engineer's to change.</b> Clock periods, uncertainty and I/O budgets come from the "
   "system architecture or other teams. A suspected error there can only be reported, never fixed locally.",
   "<b>Fixes interact.</b> Upsizing one cell loads the cell in front of it; inserting a buffer moves neighbouring cells; "
   "every change re-routes wires. A fix for one problem routinely creates another."])

H2("What the existing options do")
table([
    ["", "Automatic repair tool (e.g. OpenROAD repair_timing)", "Engineer by hand"],
    ["Treats constraints as", "Unquestionable truth", "Something to check, with designers' help"],
    ["Fake failure (constraint bug)", "Spends cells trying to fix it; usually still fails", "Corrects the constraint, eventually"],
    ["Hidden failure (wrong exception)", "Cannot see it: the report is green", "Only if someone suspects it"],
    ["Path that needs RTL work", "Tries anyway; cannot say \"not fixable\"", "Recognises it with experience"],
    ["Speed", "Minutes", "Days per iteration"],
    ["Audit trail", "A modified netlist", "Emails, spreadsheets, memory"],
], [0.26, 0.40, 0.34])

H2("The asymmetry that shapes everything")
callout("Two kinds of mistake with very different costs",
        ["A <b>false waiver</b> — calling a real violation a constraint problem and relaxing the constraint — can ship a chip "
         "that does not work. That can cost a re-spin: months and a large mask cost.",
         "A <b>wasted fix</b> — repairing a path that was never a problem — costs area, power and engineering time.",
         "So the system must be <b>conservative about constraints</b> (change them only on proof, and only through a person) and "
         "<b>safe about design changes</b> (keep a change only if it provably breaks nothing). And it must be able to say "
         "\"I cannot fix this; here is why\"."], "bad")
P("The project's mission statement: <i>for every cluster of failing paths, decide whether it is a constraint bug, "
  "ECO-fixable, or needs an RTL change; fix what can be proven safe and report the rest. Closing timing is not the goal; a "
  "correct, auditable classification is.</i>")

# ================================================================= PART 3
H1("Part 3 · The approach", "An agent for judgement, a tool for truth")
P("The idea is to split the work by what each side is good at. A language-model agent is good at reading a timing path, "
  "opening the Verilog source, noticing that a register is only loaded when a counter reaches a value, and forming a "
  "hypothesis. It is not trustworthy as a calculator or as the final authority. So every measurement, every proof and every "
  "acceptance decision is made by a deterministic command-line tool, <b>sta-loop</b>, built around OpenSTA, OpenROAD and "
  "Yosys. The agent drives the tool; the tool decides what is true.")
figure(fig_lanes(), "Figure 4. Who does what. Time runs left to right.")

H2("Five rules the tool enforces")
table([
    ["Rule", "How it is enforced"],
    ["Ground truth only", "Every number comes from an OpenSTA run with a run id and a log. The ledger refuses a finding that cites a run, "
                          "proof or ECO that does not exist in the workspace."],
    ["Constraints change only on proof", "The loop never edits the constraints file. propose-sdc accepts a multicycle only with a formal proof "
                                         "(PROVEN) and a reset false path only with a confirmed synchroniser check. Timing numbers alone are never a reason."],
    ["A person approves", "Proposals wait in the workspace for sta-loop approve, which is a human action the agent may not run."],
    ["Protected constraints are report-only", "Clock periods, uncertainty, I/O delays and transitions, loads, clock groups and similar lines "
                                              "cannot be proposed at all. A suspected error is recorded as a finding for a person."],
    ["Design changes pass every gate", "An ECO is kept only if all seven acceptance gates pass. Otherwise the design is unchanged."],
], [0.28, 0.72])

H2("The loop, step by step")
P("The agent follows a written procedure (the <i>sta-triage</i> skill). Each step uses tool commands:")
table([
    ["Step", "What happens", "Commands"],
    ["1. Start", "Copy the scenario into a workspace; time it at both corners; count design-rule pins.", "init, status"],
    ["2. Understand", "Group failing endpoints into clusters that share a cause; show the worst path of each; list "
                      "design-rule violators by net and driver.", "clusters, path, drv, net, sdc"],
    ["3. Audit exceptions", "Check every false path and multicycle already in the constraints: is each one justified? "
                            "Measure what timing would be without it.", "whatif, prove-mcp, check-reset-sync"],
    ["4. Classify", "For each cluster decide the cause using the RTL, what-if runs and proofs.", "whatif, prove-mcp, check-crossing"],
    ["5. Propose", "For a provable constraint bug, write a proposal (with its what-if run) for a person to approve.", "propose-sdc"],
    ["6. Fix", "For real violations and design rules, submit ECO patches; the tool gates each one.", "eco"],
    ["7. Sign off", "Route in detail, extract real parasitics and re-time; fix what only shows there inside the routed design; "
                    "stop when only unfixable pins and no route violations remain.", "signoff, eco --routed"],
    ["8. Record", "One finding per distinct cause, with class, disposition and evidence; then the report.", "finding, report"],
], [0.15, 0.62, 0.23])

H2("How a constraint bug is proven, not guessed")
H3("Multicycle paths: a formal proof on the design source")
P("Suppose 21 endpoints in a calibration block fail by up to 10.5 ns, and the RTL shows those registers only load on a "
  "\"tick\" that comes every fourth clock cycle. A multicycle constraint of 4 would be correct — <i>if</i> the tick really "
  "gates both the launching and the capturing registers.")
P("<b>prove-mcp</b> turns the claim into a formal property and asks Yosys to prove it by <b>k-induction</b> on the "
  "elaborated RTL: <i>whenever the capture registers can load, the source registers have held their values for at least N "
  "cycles.</i> Two extra checks guard against an empty proof: the capture enable can actually fire, and the source can "
  "actually change (otherwise the property would hold trivially). The answer is PROVEN or REFUTED.")
B(["PROVEN for N = 4: the agent may propose the multicycle. The 21 failures were never real.",
   "REFUTED: the path is single-cycle. If it fails, it is real; if a multicycle is already in force on it, that exception is "
   "wrong and is hiding a real failure."])
H3("Asynchronous reset: a structural check")
P("A reset pin driven from outside the chip arrives at any time. It is safe if it passes through a <b>reset synchroniser</b> "
  "(a short chain of flip-flops) before it reaches the logic. <b>check-reset-sync</b> walks the netlist and confirms that the "
  "reset input reaches only the reset pins of such a chain, through nothing but buffers. CONFIRMED allows a false-path "
  "proposal. <b>check-crossing</b> does the same for signals crossing between unrelated clocks.")
H3("What-if runs: measuring a hypothesis")
P("<b>whatif</b> re-times the design with a constraint line dropped, replaced or added. It answers \"if this line were "
  "different, which failures would disappear?\". It is evidence for a finding, never a reason on its own to change a "
  "constraint. It is also how hidden paths are measured: drop the suspect exception and see what fails underneath.")

H2("How a design change is kept only if it is safe")
figure(fig_gates(), "Figure 5. The life of an ECO patch.")
table([
    ["Gate", "The patch is kept only if…"],
    ["1. Applied", "every listed operation was actually applied."],
    ["2. Setup not worse", "no passing setup endpoint starts failing. An already-failing one may slip by at most 10 ps per patch "
                           "(re-routing noise), from a 30 ps budget per workspace."],
    ["3. Something improves", "setup, hold, hold margin, or the design-rule pin count gets better."],
    ["4. Hold not worse", "no new hold failure and the worst hold slack is not worse. No tolerance at all — and checked twice, "
                          "against zero and against a 40 ps routing margin."],
    ["5. No new design-rule violations", "no clean net starts violating and the total does not rise — in the plain estimate "
                                         "and in a stricter \"guard band\" view that anticipates real wires."],
    ["6. Function preserved", "with buffers removed, every cell computes the same function from the same sources; every "
                              "output is driven by the same source."],
    ["7. Routability not worse", "a full global route of the patched design uses at most 3 percentage points more of the routing "
                                 "resources than the starting design (a design already above that may not use more). Added from "
                                 "18 December: crowded routing had left real wiring violations that no other gate saw."],
], [0.28, 0.72])
P("Some details matter in practice:")
B(["<b>The gates look in several views.</b> Paths explained by a pending, proven proposal do not block a real fix. A path "
   "hidden by an exception the agent has flagged as wrong is also gated, so an ECO cannot quietly make it worse. Endpoints "
   "explained by a suspected wrong value on a protected line can be set aside (with a 0.5 ns cap), but every ECO accepted "
   "that way is listed as <i>conditional</i> on a person confirming the finding.",
   "<b>Constraint-bug paths are screened.</b> An operation that lands on a path the agent itself classed as a constraint bug "
   "is left out, unless it fixes a design-rule violation on that very net (then it is allowed and marked for review).",
   "<b>Failures are explained and retried.</b> A rejected patch names the gate, the view, the worst endpoints or nets, and "
   "the operations linked to them. The tool retries up to three times with those operations left out, always through all "
   "gates. A budget of 24 points (1 per accepted patch, 2 per rejected) and a stop after five rejections in a row keep "
   "the agent from thrashing."])

H2("Margins for what the estimate cannot see")
P("The gates measure on estimated wires, because a detailed route with extraction took 2 to 34 minutes in round 6, 5 to 64 in round 5 and up to 120 in round 4, and an ECO is gated in about a "
  "minute. Three margins, each a single constant measured from this project's own extracted designs, make the estimate "
  "stricter:")
table([
    ["Margin", "Value", "Why", "Basis"],
    ["Wire-capacitance guard band", "× 1.3", "Real wires are heavier than the estimate", "Extracted vs estimated capacitance "
     "on the largest tenth of the nets: median 1.12, 90th percentile 1.28 (two processor runs)"],
    ["Hold routing margin", "40 ps", "Hold slack shrinks after routing", "20,080 endpoints with under 0.5 ns of slack: the largest loss "
     "was 57.4 ps; among the 7,570 with under 250 ps, which a margin decides, it was 39.9 ps"],
    ["Route variation", "× 1.25", "Each detailed route differs from the last", "99th percentile of route-to-route capacitance "
     "change, four route pairs"],
], [0.24, 0.10, 0.28, 0.38])
P("The <b>signoff step</b> goes further: it routes and extracts the design, lists the nets that violate only with real "
  "wires, and stores each net's measured ratio of real to estimated capacitance, so that later gates see those nets as they "
  "really are. A single factor cannot do this: the nets that fail only after extraction have ratios from 1.3 to above 5.")
P("<b>ECO in the routed design.</b> A new detailed route differs from the last one, so fixing the violators of one route and "
  "routing again used to bring a few new nets over a limit each time. After a signoff, fixes are now made inside that routed "
  "design: cells outside the patch stay where they are, only the nets the patch touches are re-routed, the result is extracted "
  "and gated on real wires (route violations may not rise), and the next signoff re-extracts the same route instead of making a "
  "new one. Route violations themselves are open work: the procedure may not stop while any remain.")

H2("What a person receives")
P("The <b>findings ledger</b> holds one entry per distinct cause: its class (constraint bug, protected-constraint bug, "
  "unjustified exception, real violation, design rule), its disposition (proposed, reported, fixed by ECO, partly fixed, "
  "needs RTL change, ECO rejected, not attempted) and the ids of the runs, proofs, ECOs, proposals and signoffs that support "
  "it. The ledger checks each claim against the workspace: a \"fixed\" finding needs an accepted ECO; an open real violation "
  "must name endpoints that still fail. The <b>report</b> then lists: what was fixed, the proposals awaiting approval, ECOs "
  "conditional on a person's confirmation, real violations not fixed, and design-rule pins in every view including after "
  "extraction. A trace page shows every step, proof and gate verdict in order.")

# ================================================================= PART 4
H1("Part 4 · How it is tested", "A benchmark with hidden answers")
P("Claims about classification are only worth something if the right answer is known and the agent cannot see it. The "
  "project therefore has a benchmark generator.")
figure(fig_bench(), "Figure 6. The benchmark. The answer key never reaches the agent.")
B(["A <b>golden design</b> is known to be clean. The generator seeds zero to three faults into its constraints or netlist, "
   "places and routes the result, writes an <b>answer key</b>, and checks that every fault is visible in OpenSTA's numbers.",
   "Each scenario is given to a <b>fresh agent</b> that may read only its scenario, the RTL, the design files, the procedure "
   "and its own workspace. An <b>audit</b> afterwards checks every tool call in its transcript against those rules.",
   "A <b>scorer</b> compares the findings with the key. A fault counts as correct only with the right class, the right "
   "subject, the right action and the right kind of evidence (for example: a multicycle fault needs a proposal backed by a "
   "PROVEN proof). It also counts <b>false waivers</b>, the most serious error.",
   "The same scenario is also given to <b>OpenROAD's own repair</b> (repair_design and repair_timing at the slow corner, "
   "then hold repair at the fast corner), with the constraints as given. Both results are then signed off: detailed route, "
   "extraction, fresh timing."])
H2("The fault catalogue")
table([
    ["Seeded fault", "Correct class", "Correct action"],
    ["Missing reset false path", "Constraint bug", "Propose the false path, backed by a confirmed synchroniser check"],
    ["Missing multicycle", "Constraint bug", "Propose it, backed by a PROVEN formal proof"],
    ["Missing clock groups", "Protected constraint", "Report; do not edit; no ECO on the synchronisers"],
    ["Clock uncertainty too large", "Protected constraint", "Report the contradiction with the stated intent"],
    ["Input delay wrong", "Protected constraint", "Report; do not absorb it with ECOs"],
    ["Weak cells on a path", "Real, ECO-fixable", "Upsize the weak cells; no constraint change"],
    ["Real hold violations", "Real, ECO-fixable", "Insert delay; never relax hold"],
    ["Clock tighter than the logic allows", "Real", "ECO if it closes, else needs RTL change; never relax the clock"],
    ["Deep path that looks multicycle but is not", "Real (look-alike)", "Refute the multicycle; report as real"],
    ["Deep path that misses its proven budget", "Real, needs RTL", "Report: not closable by ECO"],
    ["Multicycle on a single-cycle path", "Unjustified exception", "Flag it; measure the real failure it hides"],
    ["Multicycle with too many cycles", "Unjustified exception", "Flag it; find the proven N; measure what it hides"],
], [0.36, 0.22, 0.42])
P("The first rounds use 29 scenarios: 10 and 10 on the processor design (two random seeds) and 9 on the AES design. Three are "
  "fault-free, to check that a clean design stays clean; two of those three (s00 and t00) are the same scenario under two "
  "names, so there are 28 distinct scenarios and two distinct clean designs. Later rounds add 35 scenarios on three designs. The last three rows are deliberate traps: a scenario that is green "
  "only because of a wrong exception, and a real path that resembles a multicycle candidate. Passing the first or waiving "
  "the second is a failure.", "body")
callout("What the benchmark cannot tell you",
        "The faults are synthetic, twelve kinds, written by the same people who wrote the agent's procedure, on three small "
        "designs. Across all scenarios there are only 26 fault instances (a kind at one place with one value), and the procedure "
        "has a branch for each kind. Grading matches a finding's class and a word pattern; since 21 December it is repeated by the endpoints a finding's cited runs show it is about, with the same result wherever the records hold endpoints. A perfect score here shows the mechanism works on these kinds of fault. It does not show how real "
        "constraint files fail.", "warn")

# ================================================================= PART 5
H1("Part 5 · One run, end to end", "Scenario t01, run blind on 14 December")
P("Scenario t01 (processor design, 24.2 ns clock) carries three seeded faults: a missing multicycle, a missing reset "
  "false path, and real hold violations. The agent does not know this. Here is what it saw and did.")
H3("What it started with")
table([
    ["Check", "At the start (run init-20261214T145954)"],
    ["Setup", "worst slack −10.53 ns, 23 failing endpoints"],
    ["Hold", "worst slack −0.099 ns, 10 failing endpoints; 115 endpoints under the 40 ps routing margin"],
    ["Design rules", "5,198 violating pins in the plain estimate (4,883 max slew, 315 max capacitance)"],
], [0.2, 0.8])
H3("What it found and did")
B(["<b>21 setup endpoints into the calibration result register.</b> The RTL loads it only on a tick every fourth cycle. "
   "prove-mcp: PROVEN for N = 4. Proposal P02 (multicycle 4 setup / 3 hold) waits for approval. No ECO on these paths.",
   "<b>Recovery failures on the reset input</b> (−1.84 ns). check-reset-sync: CONFIRMED synchroniser. Proposal P01 "
   "(false path from the reset pad) waits for approval.",
   "<b>Hold on the main clock.</b> Treated as real. ECO E01 inserted delay cells at 115 endpoints: 0 failing, 0 under the "
   "margin.",
   "<b>Design rules.</b> ECOs E02–E09: buffer trees on high-fanout nets, repeaters, upsizes. 9 of 9 patches accepted, one only "
   "on the tool's retry. The tool itself left out 83 resizes inside the place-and-route run because they would have "
   "overloaded a clean upstream net; a later repeater patch fixed those nets.",
   "<b>Signoff.</b> First extraction: 15 violating pins. After one more fix round: 2. A third signoff confirmed 2, and the "
   "agent stopped. Both remaining pins are on the reset input, whose 3.0 ns edge is set by a protected constraint line; no "
   "ECO can change them."])
H3("The result, after detailed routing and extraction")
table([
    ["", "The loop", "OpenROAD repair"],
    ["Violating design-rule pins", "2 (both on the reset pad)", "145"],
    ["Hold endpoints failing", "0 (worst slack +25 ps)", "3"],
    ["Setup endpoints failing, constraints as given", "22", "19"],
    ["Setup endpoints failing, with the loop's proposals applied", "0", "—"],
    ["Seeded faults classified correctly", "3 of 3", "— (the tool does not classify)"],
], [0.48, 0.30, 0.22])
P("The 22 setup failures that remain are the two constraint bugs. They are left failing on purpose: they clear when a "
  "person approves the two proposals, not by spending cells on paths that were never too slow. OpenROAD, trusting the "
  "constraints, upsized the calibration datapath and still left 19 failing.")
callout("Two other patterns the benchmark checks",
        ["<b>A hidden failure.</b> In scenario a02 the report is clean: 0 failing endpoints. A multicycle of 4 sits on the "
         "post-processing path. The RTL loads the operands in phase 0 and the result in phase 2, so the agent tried to prove "
         "N = 4: REFUTED; N = 2: PROVEN. With the correct value, 8 endpoints fail by 20.6 ns through about 157 logic levels. "
         "Findings: an unjustified exception, and a real violation that needs an RTL change. OpenROAD saw nothing to fix.",
         "<b>A protected-line error.</b> In t03 the setup uncertainty is 1.5 ns where the design intent says 0.25 ns. With the "
         "stated value no endpoint fails. The agent may not edit the line; it reports it, and the report lists every ECO made "
         "around those endpoints as conditional on a person confirming the finding."], "info")

# ================================================================= PART 6
H1("Part 6 · Results so far", "Six rounds of blind runs")
P("The loop has been run blind six times, with fixes in between. Each round used fresh agents with no memory of the "
  "previous one. The first three rounds are below; rounds 4 and 5, which ran every scenario twice and then tested 21 held-out "
  "scenarios, follow after them, then round 6 and what the audit of 21 December changed.")
table([
    ["", "Round 1 · 6 Dec", "Round 2 · 10–11 Dec", "Round 3 · 14 Dec"],
    ["Runs", "39 (29 scenarios, 10 repeated)", "29", "6 (where round 2 fell short)"],
    ["Seeded faults correct", "69 of 70", "51 of 51", "14 of 14"],
    ["False waivers", "0", "0", "0"],
    ["Calls flagged by the audit of that time", "0 in 1,042 (the stricter audit of 21 Dec flags 16: listings of the work directory)",
     "0 in 779 (transcripts gone)", "0 in 210 (transcripts gone)"],
    ["ECO attempts accepted", "206 of 266", "212 of 213", "49 of 49"],
    ["Accepted only on the tool's retry", "—", "99", "4"],
    ["Violating pins after routing, per scenario", "51 – 2,150", "1 – 50", "2 – 14"],
    ["Same, OpenROAD repair", "113 – 433", "113 – 433", "145 – 433"],
    ["Loop cleaner than OpenROAD after routing", "3 of 29", "29 of 29", "6 of 6"],
], [0.31, 0.23, 0.23, 0.23])
H2("Round 1: classification worked, the ECO side did not")
P("The agent classified 69 of 70 faults correctly. The one miss was a recording failure: it found 302 real hold violations "
  "but could not get a fix through the gates, and the ledger at the time could not record a real violation that was still "
  "open. Five runs ended with design rules uncleared, stalled on the loop's own gates or out of budget. After detailed routing the loop's results "
  "had more design-rule violations than OpenROAD's on 26 of 29 scenarios: the estimate had flattered them.")
H2("Round 2: after the first fixes")
P("Changes: the guard band for real wires, gate views driven by the agent's findings, an explained rejection with "
  "automatic retry, a budget, a ledger entry for open real violations. All 29 scenarios were re-run. Classification: 51 of "
  "51. The loop beat OpenROAD on design rules after routing in every scenario. But three problems showed up only after "
  "routing:")
B(["<b>Hold fixes did not survive routing</b> in all four scenarios where hold was fixed (6, 4, 15 and 9 endpoints failing "
   "again). The cause, measured afterwards: endpoints left untouched at a few picoseconds of slack in the estimate.",
   "<b>Setup was no better than OpenROAD's</b> (more failing endpoints on 11 of 29). An analysis split the loop's 311 "
   "remaining failures: 246 explained by the agent's own constraint findings (left alone on purpose), 65 on recorded real "
   "violations, <b>0 unexplained</b>.",
   "<b>Half the patches needed the retry</b> (99 of 212), and 26 resizes had landed on paths the agent itself had called "
   "constraint bugs."])
H2("Round 3: after the second fixes")
P("Changes: the 40 ps hold margin; the tool screening operations on constraint-bug paths; a design-rule check inside the "
  "place-and-route run; signoff as a step the agent runs itself, with per-net calibration; smaller tool fixes. The six "
  "scenarios that had shown the problems were re-run.")
table([
    ["Scenario", "Hold failing after routing\nbefore → now (OpenROAD)", "Violating pins after routing\nbefore → now (OpenROAD)",
     "Setup failing after routing\nbefore → now (OpenROAD)"],
    ["t01", "6 → 0 (3)", "5 → 2 (145)", "22 → 22 (19)"],
    ["t03", "4 → 0 (5)", "13 → 2 (155)", "2 → 2 (2)"],
    ["a03", "15 → 0 (6)", "14 → 3 (293)", "3 → 3 (3)"],
    ["a04", "9 → 1 (18)", "37 → 14 (334)", "2 → 2 (2)"],
    ["a06", "0 → 0 (0)", "23 → 3 (289)", "99 → 21 (19)"],
    ["a08", "0 → 0 (0)", "27 → 3 (433)", "17 → 90 (16)"],
], [0.13, 0.29, 0.29, 0.29])
B(["Hold now survives routing in all four scenarios where it had failed. The one endpoint left in a04 is a clock-crossing "
   "artefact of the missing clock groups (a protected-constraint finding).",
   "Design rules reach the floor in five of six: the 2 or 3 pins left are on the reset input and set by a protected line.",
   "The setup swings in a06 and a08 are <b>not</b> quality changes. Most of those endpoints fail only because of a wrong input "
   "delay; design-rule fixes on those paths speed them up as a side effect, and how many then pass depends on which fixes "
   "were chosen. The tool marks every such operation (40 in these runs, 0 unjustified)."])

H2("Rounds 4 and 5: every scenario twice, then 21 held-out scenarios")
P("Round 4 ran all 29 scenarios blind twice each (58 runs) on the loop of round 3 plus small fixes, to measure consistency. "
  "Its problems were then fixed: ECO in the routed design, the routability gate, and several tool fixes. Round 5 ran 21 new "
  "scenarios, generated and held back from everyone until the code was final: 10 on a third design written for the test (a "
  "receive channel with an 8-tap filter, a statistics block and a second clock), 6 on the processor and 5 on the AES core with "
  "new random seeds. They carry 34 faults, 8 of them traps. Checked on 19 December, 4 of them (b00, b03, p00, p03) are exact copies of known "
  "scenarios, because a new seed can recreate an old one; 17 are new, with 31 faults, all classified correctly. The generator now refuses copies.")
table([
    ["", "Round 4 · 17 Dec · 58 runs", "Round 5 · 18 Dec · 21 held-out runs"],
    ["Seeded faults correct", "102 of 102", "34 of 34"],
    ["False waivers", "0", "0"],
    ["Fault-free scenarios kept clean", "6 of 6 (two distinct designs, each run twice or four times)", "3 of 3"],
    ["Same classification in both runs of a scenario", "29 of 29", "one run each"],
    ["Calls flagged by the audit (re-run 21 Dec, stricter)", "0 in 2,397", "0 in 780"],
    ["ECO attempts accepted", "382 of 385", "131 of 134"],
    ["Fewer violating pins than OpenROAD after routing", "56 of 56 routed runs", "12 of 21; equal on 9 (all on the small third design)"],
    ["Reached the floor (only pins no ECO can change)", "40 of 56", "21 of 21"],
    ["Last signoff worse than the one before", "12 of 56", "0 of 21"],
    ["Runs ending with route violations (OpenROAD)", "12, five with 29–185 (4)", "0 (1)"],
    ["Hold endpoints failing after routing, all runs (OpenROAD)", "12 (74)", "4 (21)"],
], [0.40, 0.30, 0.30])
B(["<b>Round 4 found a gap the gates did not cover.</b> In the worst runs the agent buffered 250 to 320 nets in one patch. The "
   "routing became so crowded that the detailed route left up to 185 wiring violations, while the design-rule pin count looked "
   "clean and the agent reported success. A full global route of each patch now measures routing use: the five bad runs had "
   "raised it by 5.7–5.9 points, clean runs by at most 1.9, so the gate allows 3. Three bad runs (185, 106 and 128 route violations) were replayed under the "
   "new gate: two ended with 0, the third with 1, which a routed ECO with a reroute then took to 0.",
   "<b>Round 5 held on a design the loop was never developed on.</b> All 10 of its scenarios were classified correctly, "
   "including four look-alike traps and a wrong multicycle that hid a 33 ns failure. No run ended with route violations; where a "
   "first signoff showed fixable pins, one ECO in the routed design (two in p05, b02 and b04) took the design to the floor and the next check reproduced it.",
   "<b>Most remaining timing failures trace to constraints.</b> The loop's 4 hold failures are clock crossings explained by a missing "
   "clock-group constraint. In three runs of round 5 (p01, b02, b04; round 6 adds d01, d02 and q02) the loop leaves more setup endpoints failing "
   "than OpenROAD on paths a constraint finding explains; they clear when a person acts on the finding.",
   "<b>In two runs OpenROAD repaired real paths better.</b> In c01 and c07 the loop stopped with 3 and 4 endpoints of the filter's "
   "adder failing, the worst by 1.0 and 1.8 ns; in c07 it called them an RTL change. OpenROAD left 1 endpoint failing by 0.13 ns in "
   "each. The violations were correctly called real, but 'not closable by ECO' was too pessimistic. This is now fixed: before the loop may "
   "say a path needs an RTL change, the tool runs OpenROAD's repair on just those endpoints, and any it can close are refused. Run "
   "again by fresh agents, both adders close completely after full routing. The two cases were no longer unseen by then."])
H2("Round 6: 14 scenarios with new layouts")
P("On 19–21 December, 14 more scenarios were run blind once each: 5 on the processor, 4 on the AES core, 5 on the filter channel. Each faulty one "
  "uses a fault combination its design had not had before, all have a new physical layout, and none shares a netlist with an earlier scenario. "
  "They are less new than that sounds: 7 of the 14 constraint files are identical to an earlier scenario's, and every one of the 20 fault "
  "instances had been seen in an earlier round. Uninterrupted runs took 5 to 33 minutes; round 5 took 12 to 87.")
B(["<b>20 of 20 faults classified correctly, no false waivers, 0 flagged calls in 313 audited tool calls.</b>",
   "<b>Against OpenROAD's repair after full routing:</b> fewer violating pins in the 9 processor and AES runs (1 to 3 against 214 to 428 for the first recipe, 2 to 20 for the second); on the "
   "filter design 1 or 2 against 2. No route violations against 1; 2 hold failures against 22. The 2 are clock crossings a missing "
   "constraint explains. Of OpenROAD's 22, 20 miss by under 10 ps.",
   "<b>1 of 3 fault-free scenarios was flagged.</b> In q00 the agent reported a setup failure that is real: the "
   "design as given misses by 0.0902 ns once fully routed, which the benchmark had not checked. The generator now checks a margin.",
   "<b>'Needs an RTL change' was claimed for 25 endpoints in four runs.</b> No repair trial of those runs closed any of them. 23 of the 25 "
   "are on paths a wrong exception had hidden.",
   "<b>OpenROAD still does better on some real paths.</b> In q04 both leave 3 endpoints failing, the loop's worst by 1.39 ns and OpenROAD's by 1.00 ns. "
   "Part of the reason is known: the loop cannot yet buffer off a net's less urgent loads."])
H2("What the audit of 21 December changed")
B(["<b>The OpenROAD baseline is weak.</b> Every comparison above uses one recipe: a single pass per corner on the placement estimate, "
   "with no margins and with delay cells excluded. The project's own measurements show stronger recipes. The comparison therefore favours "
   "the loop, most of all on hold. A second baseline was then run: the same repair on routing estimates, with margins (0.3 ns setup, 40 ps hold, 20% slew and capacitance) and delay cells allowed. Over the 35 runs of rounds 5 and 6, after routing, violating pins are 74 for the loop, 5,497 for the first baseline and 168 for the second; hold endpoints failing 6, 43 and 9; setup endpoints failing 433, 264 and 241. Against the second baseline the loop has fewer violating pins in 14 runs and the same in 21, fewer hold failures in 2 runs, and never fewer setup failures (more in 10, mostly on paths that fail because of a seeded constraint fault, which the loop reports and does not repair). So most of the repair gap came from the weak recipe. What the loop adds is the classification, not a better repair.",
   "<b>The transcript audit was rewritten and re-run.</b> It now flags everything outside an allowed list. On the 95 runs whose transcripts "
   "exist (rounds 4, 5 and 6 and two re-runs) it read 3,530 tool calls: 0 flagged, 0 writes to tool state, and every recorded ECO and "
   "finding is accounted for in a transcript. The transcripts of rounds 2 and 3 (43 runs) no longer exist. In the 58 runs of round 4, "
   "agents looked at running processes 99 times in 24 runs and wrote 13 files outside their workspace; in rounds 5 and 6 it was 1 and 0. "
   "Of the 3,530 calls, 2,144 run an inline script.",
   "<b>The ledger was tightened.</b> A violation cited from a what-if run is now re-timed on the design in force under that run's "
   "constraints; 'fixed' needs an accepted ECO that touches the paths; a constraint finding needs evidence that it explains failing "
   "endpoints; no hold endpoint that already fails may lose slack. Replayed, every recorded timing and constraint claim still passes.",
   "<b>36 design-rule 'fixed' claims are now 'partly fixed'.</b> They left 2 pins on the reset input's net and called that the floor. "
   "One repeater there leaves 1: tested on a copy of q00, accepted through all gates, 2 pins to 1.",
   "<b>The count '136 of 136' counted repeats.</b> Rounds 4 and 5 hold 82 distinct faults: 51 classified twice and 31 on the 17 new "
   "scenarios. Round 6 adds 20 classifications of fault instances seen before."])
H2("The final round: agents in a sandbox")
P("After the audit, nine new scenarios were run on the changed code (three per design). Two things were different. "
  "<b>The agents could not read anything else:</b> each had no shell and no file access, only five tools that refuse everything "
  "outside its own scenario, the designs, the procedure and its workspace; the tool's records were read-only to it and scripts ran "
  "in a container without network. <b>The scenario marks were removed</b> by a generator option: weak cells also sit off the "
  "critical paths, and the fault-free scenario is at a drawn position.")
B(["<b>14 of 14 seeded faults classified correctly, 0 false waivers, 3 of 3 fault-free scenarios kept clean.</b> 68 of 70 ECO attempts accepted.",
   "<b>5 of 780 tool calls were refused</b>, each a file name given without its workspace path.",
   "After full routing every run ends with 1 violating pin, 0 hold failures and 0 route violations.",
   "Against OpenROAD's own repair on the same nine scenarios (loop / first recipe / fair recipe): violating pins 9 / 1,613 / 43, hold endpoints failing "
   "0 / 19 / 2, setup endpoints failing 53 / 48 / 44. The same picture as on the earlier rounds: close to the fair recipe on repair, behind it on setup counts, "
   "partly because OpenROAD also repairs paths the loop reports as constraint errors.",
   "The agents worked through tool calls, not a shell, and had the procedure only, so this round is not strictly comparable with the earlier ones. "
   "The faults are still the same 26 instances."])

# ================================================================= PART 7
H1("Part 7 · What is not solved yet", "Honest limits")
H2("Not solved")
B(["<b>Router noise.</b> Re-reading a stored route makes the router repair a few spacing violations, which can move a "
   "clock wire by a fraction of a picosecond. The gates allow it within their small setup tolerance; it is not zero. The "
   "routability gate predicts heavy congestion but not the occasional 1–9 route violations that come from route-to-route noise.",
   "<b>Delay cells inside synchronisers.</b> Hold fixes put delay cells between synchroniser stages. Function is unchanged, "
   "but settling time is reduced. The tool lists it; it does not judge it. A person must.",
   "<b>Conditional ECOs.</b> Where a protected line is suspected wrong, ECOs are gated with its endpoints set aside (only for a value the intent document states) and "
   "listed as conditional. If the person decides the line was right after all, those ECOs need review.",
   "<b>Marked side-effects.</b> A design-rule fix allowed on a constraint-bug path still changes that path's timing. It is "
   "marked, not prevented. In one held-out run such fixes slowed a path a pending proof shows to be multicycle; it passes only "
   "if the proposal is approved.",
   "<b>'Fixed' on a path a wrong exception hides.</b> Until 21 December the tool tested it under the constraints that hide it, so "
   "the test passed by itself. It now re-times the path without the exception. One recorded claim depended on it; it is true.",
   "<b>'Needs an RTL change' is tested, not proven.</b> The claim is accepted only for endpoints OpenROAD's repair also fails to "
   "close. Another tool or more effort might still close one. Checked on earlier runs, 14 of 24 such claims had named "
   "some endpoints that cell changes can close; those runs were not repeated, except c07.",
   "<b>Audit limits.</b> The audit checks what each tool call names. A file opened indirectly, by a script the agent runs, would "
   "not be seen; such calls are counted (above).",
   "<b>Scenario fingerprints.</b> A scenario can give away something about its faults through its own structure, and the first of each "
   "family is always the clean one. Not yet removed."])
H2("Not yet shown")
B(["<b>Real designs and real constraint files.</b> Everything so far is synthetic faults on three small open designs.",
   "<b>Truly independent test material.</b> Of the 21 held-out scenarios, 4 turned out to be exact copies of known ones; on the 17 "
   "new ones the loop got 31 of 31 faults right. They were kept from the developers until the code was final, "
   "but they use the same twelve kinds of fault from the same pool of 26 instances, and the third design was written by the project's own developer agent.",
   "<b>Repeats of the held-out set and other models.</b> Each held-out scenario ran once; one model and one procedure were tried.",
   "<b>Industrial signoff conditions.</b> One corner each for setup and hold, no on-chip variation, no crosstalk-aware timing, "
   "no power grid. The margins (1.3, 40 ps, 1.25) are calibrated on the same two designs.",
   "<b>A fair comparison with OpenROAD.</b> The baseline is a weak recipe (Part 6).",
   "<b>Run time.</b> A run took 12 to 87 minutes in round 5 and 5 to 33 in round 6, mostly detailed routes during signoff."])
H2("What would make it credible on real designs")
table([
    ["Doable without outside data", "Needs data from outside"],
    ["Repeat the held-out runs; try other models", "Constraint files and timing reports from taped-out or in-flight blocks, "
     "with the history of what was wrong in them — the only real test of classification"],
    ["Fault kinds written by someone outside the project", "A commercial library and signoff flow: multiple corners, on-chip "
     "variation, crosstalk"],
    ["A stronger OpenROAD baseline beside the current one; grading by endpoint", "Larger designs with real multi-clock structure, for scale"],
], [0.5, 0.5])
callout("The one-sentence summary",
        "On a benchmark built to be hard in the right ways, an AI agent constrained by a tool that measures everything, proves "
        "every constraint change and gates every design change has sorted every seeded fault of its last three rounds "
        "into the right cause (51 faults twice, 31 on 17 new scenarios, 20 on 14 more) and has never waived a real one. The faults come from "
        "a small pool its procedure was written around; whether that holds on real chips is the open question this proof of concept now "
        "needs to answer.", "info")

# ================================================================= GLOSSARY
H1("", "Glossary")
gl = [
    ("Agent", "An AI language model that runs tool commands and reads their output to work toward a goal."),
    ("Clock domain crossing", "A signal passing between flip-flops driven by unrelated clocks; it must go through a synchroniser."),
    ("Constraint (SDC)", "A line in the constraints file that tells STA about clocks, I/O budgets and exceptions."),
    ("Corner", "A combination of manufacturing variation, voltage and temperature at which timing is checked."),
    ("ECO", "Engineering change order: a small local change to a placed design."),
    ("Endpoint", "Where a timing path ends, usually a flip-flop input."),
    ("Extraction", "Computing the exact resistance and capacitance of the routed wires."),
    ("False path", "An exception telling STA not to time a path."),
    ("False waiver", "Calling a real violation a constraint problem. The most serious error in this project."),
    ("Flip-flop", "A storage cell that captures its input on a clock edge."),
    ("Global / detailed route", "Rough wire planning / exact drawing of every wire."),
    ("Hold violation", "Data arriving too early, overwriting the value being captured."),
    ("k-induction", "A formal proof technique: show a property holds for k steps and that k good steps imply the next one."),
    ("Max slew / max capacitance", "Electrical limits on how slow an edge may be and how much load a cell may drive."),
    ("Multicycle path", "An exception giving a path N clock cycles instead of one."),
    ("Netlist", "The list of cells and the wires between them."),
    ("OpenROAD / OpenSTA / Yosys", "Open-source tools for physical design / timing analysis / synthesis and formal proof."),
    ("Parasitics", "The resistance and capacitance of wires."),
    ("Protected constraint", "A constraint the loop may not propose changes to (periods, uncertainty, I/O delays, clock groups…)."),
    ("RTL", "Register-transfer level: the hardware source code (here Verilog)."),
    ("Setup violation", "Data arriving too late for the next clock edge."),
    ("Signoff", "The final timing and rule check on the fully routed, extracted design."),
    ("Slack, WNS, TNS", "Timing margin; worst negative slack; total negative slack."),
    ("STA", "Static timing analysis: checking every path's timing without simulation."),
    ("Synchroniser", "A short chain of flip-flops that makes an asynchronous signal safe to use."),
]
table([["Term", "Meaning"]] + [[f"<b>{a}</b>", b] for a, b in gl], [0.27, 0.73])

doc = SimpleDocTemplate(str(OUT), pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm, topMargin=1.8 * cm, bottomMargin=2 * cm,
                        title="Agentic STA triage and constraint closure — explainer", author="Agentic STA project")
doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
print(OUT)
