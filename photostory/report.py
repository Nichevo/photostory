"""Lay out the PDF: a cover page with an overview, then one page per trip."""
import io
import math
import os
from datetime import datetime

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from . import geo, maps, trips
from .images import jpeg_bytes, open_upright

PAGE_W, PAGE_H = A4
M = 40  # page margin
INK = HexColor("#1f2328")
MUTED = HexColor("#6a737d")
ACCENT = HexColor("#c8283c")
RULE = HexColor("#d0d7de")
TINT = HexColor("#fbecee")

_FONT_CANDIDATES = [
    ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
]


def _fonts():
    """Use a Unicode TrueType font when one is installed, so names like "Kraków" print correctly."""
    for reg, bold in _FONT_CANDIDATES:
        if os.path.exists(reg) and os.path.exists(bold):
            try:
                pdfmetrics.registerFont(TTFont("PS", reg))
                pdfmetrics.registerFont(TTFont("PS-Bold", bold))
                return "PS", "PS-Bold"
            except Exception:
                continue
    return "Helvetica", "Helvetica-Bold"


# Arial has no Chinese, Japanese or Korean characters, so those are drawn with one of these: (regular, bold).
_EXTRA_FONTS = [
    ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc"),
    ("C:/Windows/Fonts/simsun.ttc", "C:/Windows/Fonts/simhei.ttf"),
    ("C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/malgunbd.ttf"),
    ("C:/Windows/Fonts/YuGothR.ttc", "C:/Windows/Fonts/YuGothB.ttc"),
    ("C:/Windows/Fonts/LeelawUI.ttf", "C:/Windows/Fonts/LeelaUIb.ttf"),  # Thai
    ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf",) * 2,
    ("/System/Library/Fonts/STHeiti Light.ttc", "/System/Library/Fonts/STHeiti Medium.ttc"),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",) * 2,
    ("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",) * 2,
]


def _extra_fonts():
    """[(regular, bold)] names of the installed fonts to use for characters the main font lacks."""
    out = []
    for n, (reg, bold) in enumerate(_EXTRA_FONTS):
        if os.path.exists(reg):
            try:
                pdfmetrics.registerFont(TTFont(f"PSX{n}", reg))
                heavy = f"PSX{n}"
                if bold != reg and os.path.exists(bold):
                    pdfmetrics.registerFont(TTFont(f"PSX{n}-Bold", bold))
                    heavy += "-Bold"
                out.append((f"PSX{n}", heavy))
            except Exception:
                continue
    if not out:
        # A last resort: named in the PDF but not included in it, so the reader's PDF viewer supplies it.
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        out.append(("STSong-Light", "STSong-Light"))
    return out


def _has(font, ch):
    """Can this font draw this character?"""
    face = pdfmetrics.getFont(font).face
    glyphs = getattr(face, "charToGlyph", None)
    if glyphs is not None:
        return ord(ch) in glyphs
    if font == "STSong-Light":
        return 0x2E80 <= ord(ch) <= 0x9FFF or 0xFF00 <= ord(ch) <= 0xFFEF
    try:
        ch.encode("cp1252")
        return True
    except UnicodeEncodeError:
        return False


def fmt_day(d):
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b %Y')}"


def fmt_range(a, b):
    if a == b:
        return f"{a.day} {a.strftime('%b %Y')}"
    if (a.year, a.month) == (b.year, b.month):
        return f"{a.day}–{b.day} {b.strftime('%b %Y')}"
    if a.year == b.year:
        return f"{a.day} {a.strftime('%b')} – {b.day} {b.strftime('%b %Y')}"
    return f"{a.day} {a.strftime('%b %Y')} – {b.day} {b.strftime('%b %Y')}"


def _d(s):
    return datetime.fromisoformat(s)


def caption(trip, p):
    text = (trip.get("captions") or {}).get(p["path"]) or (trip.get("events") or {}).get(p["path"]) or ""
    return text.strip()


def events(trip):
    """Highlighted moments in a trip, e.g. "Got engaged": [(photo, label)] in time order."""
    starred = set(trip.get("stars") or []) | {k for k, v in (trip.get("events") or {}).items() if v.strip()}
    photos = sorted((p for p in trip["photos"] if p["path"] in starred), key=lambda p: p["time"])
    return [(p, caption(trip, p) or _place(trip, p) or "Highlight") for p in photos]


def _place(trip, p):
    if p.get("stop") is not None and p["stop"] < len(trip["stops"]) and p["stop"] in trips.shown_stops(trip):
        return geo.place_label(trip["stops"][p["stop"]].get("place") or {})
    return ""


def count(n, thing):
    return f"{n} {thing}" + ("" if n == 1 else "s")


def _nights(n):
    return "day trip" if n == 0 else f"{n} night" + ("" if n == 1 else "s")


class Report:
    def __init__(self, project, out_path):
        self.p = project
        self.trips = [t for t in project["trips"] if t.get("include", True)]
        self.c = canvas.Canvas(out_path, pagesize=A4)
        self.c.setTitle(project.get("title") or "Travel together")
        self.c.setAuthor(" & ".join(project.get("people") or []))
        self.font, self.bold = _fonts()
        self.extra = None  # looked up when first needed: large font files
        self.font_for = {}
        self.page = 0
        photos = [p for t in self.trips for p in t["photos"]]
        self.sources = (["from Google Maps Timeline"] if any(p.get("loc_src") == "timeline" for p in photos) else []) + (
            ["from photo file names"] if any(p.get("time_src") == "name" for p in photos) else []) + (
            ["entered by hand"] if any(trips.typed_place(t) for t in self.trips) else [])

    # --- small drawing helpers -------------------------------------------------------------------
    def runs(self, s, bold=False):
        """Split text into [(font, text)] so each character is in a font that has it. Characters no
        installed font has (e.g. emoji) are left out rather than printed as empty boxes."""
        out = []
        for ch in s:
            key = (ch, bold)
            if key not in self.font_for:
                main = self.bold if bold else self.font
                if _has(main, ch):
                    self.font_for[key] = main
                else:
                    if self.extra is None:
                        self.extra = _extra_fonts()
                    self.font_for[key] = next((f[bold] for f in self.extra if _has(f[bold], ch)), None)
            font = self.font_for[key]
            if font is None:
                continue
            if out and out[-1][0] == font:
                out[-1][1] += ch
            else:
                out.append([font, ch])
        return out

    def width(self, s, size, bold=False):
        return sum(pdfmetrics.stringWidth(t, f, size) for f, t in self.runs(s, bold))

    def text(self, x, y, s, size=10, bold=False, color=INK, align="left"):
        c = self.c
        c.setFillColor(color)
        if align != "left":
            x -= self.width(s, size, bold) / (1 if align == "right" else 2)
        for font, t in self.runs(s, bold):
            c.setFont(font, size)
            c.drawString(x, y, t)
            x += pdfmetrics.stringWidth(t, font, size)

    def fit(self, s, size, width, bold=False):
        """Shorten s with an ellipsis until it fits in width."""
        if self.width(s, size, bold) <= width:
            return s
        while s and self.width(s + "…", size, bold) > width:
            s = s[:-1]
        return s + "…"

    def wrap(self, s, size, width, bold=False):
        lines = []
        for para in s.splitlines() or [""]:
            line = ""
            for word in para.split():
                trial = (line + " " + word).strip()
                if self.width(trial, size, bold) <= width:
                    line = trial
                    continue
                if line:
                    lines.append(line)
                # Chinese and Japanese have no spaces, so a "word" can be longer than the line.
                while len(word) > 1 and self.width(word, size, bold) > width:
                    n = 1
                    while self.width(word[:n + 1], size, bold) <= width:
                        n += 1
                    lines.append(word[:n])
                    word = word[n:]
                line = word
            lines.append(line)
        return lines

    def image(self, img, x, y, w, h, contain=True, quality=78, align_bottom=False):
        """Draw a PIL image inside the box (x, y, w, h), keeping its shape.

        align_bottom sits it on the box's bottom edge so captions under a row line up."""
        iw, ih = img.size
        s = min(w / iw, h / ih) if contain else max(w / iw, h / ih)
        dw, dh = iw * s, ih * s
        # Passing JPEG bytes lets reportlab embed them as-is, which keeps the PDF small.
        data = ImageReader(io.BytesIO(jpeg_bytes(img, quality)))
        dy = 0 if align_bottom else (h - dh) / 2
        self.c.drawImage(data, x + (w - dw) / 2, y + dy, dw, dh)
        return x + (w - dw) / 2, y + dy, dw, dh

    def star(self, cx, cy, r, color):
        c = self.c
        path = c.beginPath()
        for k in range(10):
            a = math.pi / 2 + k * math.pi / 5
            rr = r if k % 2 == 0 else r * 0.45
            pt = (cx + rr * math.cos(a), cy + rr * math.sin(a))
            path.moveTo(*pt) if k == 0 else path.lineTo(*pt)
        path.close()
        c.setFillColor(color)
        c.drawPath(path, stroke=0, fill=1)

    def marked(self):
        return f" Any {' or '.join(self.sources)} are marked." if self.sources else ""

    def footer(self):
        self.page += 1
        self.c.setStrokeColor(RULE)
        self.c.line(M, 30, PAGE_W - M, 30)
        note = "Dates and places are taken from the metadata (EXIF) stored in the original photo files"
        note += "." + self.marked()
        for k, line in enumerate(self.wrap(note, 7, PAGE_W - 2 * M - 50)[:2]):
            self.text(M, 18 - 9 * k, line, 7, color=MUTED)
        self.text(PAGE_W - M, 18, f"Page {self.page}", 7, color=MUTED, align="right")
        self.c.showPage()


    # --- pages -----------------------------------------------------------------------------------
    def build(self):
        self.cover()
        if len(self.trips) > 1:
            self.mini_maps()
        for n, t in enumerate(self.trips, 1):
            self.trip_page(n, t)
        self.c.save()

    def cover(self):
        p = self.p
        people = p.get("people") or []
        title = p.get("title") or ("Travelling together: " + " & ".join(people) if people else "Travelling together")
        y = PAGE_H - M - 20
        size = next((s for s in (22, 20, 18, 16) if self.width(title, s, True) <= PAGE_W - 2 * M), 16)
        lines = self.wrap(title, size, PAGE_W - 2 * M, bold=True)
        if len(lines) > 2:
            lines = [lines[0], self.fit(" ".join(lines[1:]), size, PAGE_W - 2 * M, bold=True)]
        for k, line in enumerate(lines):
            y -= size * 1.25 if k else 0
            self.text(M, y, line, size, bold=True)
        y -= size
        starts = [_d(t["start"]).date() for t in self.trips]
        ends = [_d(t["end"]).date() for t in self.trips]
        if self.trips:
            nights = sum(t["nights"] for t in self.trips)
            sub = (f"{count(len(self.trips), 'trip')}, {count(nights, 'night')} away together, "
                   f"{fmt_range(min(starts), max(ends))}")
        else:
            sub = "No trips selected"
        self.text(M, y, sub, 11, color=MUTED)
        y -= 16

        if self.trips:
            hero = cover_photo(self.p, self.trips)
            if hero:
                try:
                    img = crop_to(open_upright(hero["path"], 1600), COVER_PHOTO_BOX, hero.get("boxes"))
                    self.image(img, M, y - COVER_PHOTO_BOX[1], *COVER_PHOTO_BOX)
                    y -= COVER_PHOTO_BOX[1] + 8
                except Exception:
                    pass
            spec = cover_map(self.trips)
            if spec["points"]:
                img = render_map(spec, COVER_MAP_BOX, self.p.get("cover_map_view"))
                self.image(img, M, y - COVER_MAP_BOX[1], *COVER_MAP_BOX, quality=90)
                y -= COVER_MAP_BOX[1] + 24

        # Summary table
        cols = [(M, "No."), (M + 30, "Destination"), (M + 290, "Dates"), (M + 430, "Nights"), (M + 478, "Photos")]
        row_h = 17

        def header(y):
            for x, h in cols:
                self.text(x, y, h, 8, bold=True, color=MUTED)
            self.c.setStrokeColor(RULE)
            self.c.line(M, y - 5, PAGE_W - M, y - 5)
            return y - row_h

        y = header(y)
        for n, t in enumerate(self.trips, 1):
            if y < 60:
                self.footer()
                y = header(PAGE_H - M - 10)
            a, b = _d(t["start"]).date(), _d(t["end"]).date()
            self.text(cols[0][0], y, str(n), 9)
            self.text(cols[1][0], y, self.fit(t.get("title", ""), 9, 250), 9)
            self.text(cols[2][0], y, fmt_range(a, b), 9)
            self.text(cols[3][0], y, str(t["nights"]), 9)
            self.text(cols[4][0], y, str(t["photo_count"]), 9)
            y -= row_h

        highlights = [(n, ph, label) for n, t in enumerate(self.trips, 1) for ph, label in events(t)]
        if highlights:
            y -= 12
            if y < 90:
                self.footer()
                y = PAGE_H - M - 10
            self.text(M, y, "HIGHLIGHTS", 8, bold=True, color=ACCENT)
            y -= 16
            for n, ph, label in highlights:
                if y < 60:
                    self.footer()
                    y = PAGE_H - M - 10
                self.star(M + 4, y + 3, 4.5, ACCENT)
                self.text(M + 14, y, self.fit(label, 9, 250, bold=True), 9, bold=True)
                where = _place(self.trips[n - 1], ph)
                self.text(M + 290, y, self.fit(f"{fmt_day(_d(ph['time']).date())}  ·  Trip {n}"
                                              + (f"  ·  {where}" if where else ""), 9, PAGE_W - 2 * M - 290), 9)
                y -= row_h

        y -= 10
        note = p.get("cover_note") or (
            "Each following page shows one trip: a map of the places we visited, the dates, and a few of the "
            "photos we took together. Trips were found from the date, time and GPS location recorded "
            "automatically by our phones and cameras in each photo."
            + self.marked().replace("Any", "Any dates or places"))
        for line in self.wrap(note, 9, PAGE_W - 2 * M):
            if y < 50:
                break
            self.text(M, y, line, 9, color=MUTED)
            y -= 13
        self.footer()

    def mini_maps(self):
        """A page (or more) with a small map of each trip."""
        cols, rows = 2, 3
        gap = 16
        cw = (PAGE_W - 2 * M - gap) / cols
        mh = 165
        for start in range(0, len(self.trips), cols * rows):
            y = PAGE_H - M - 6
            self.text(M, y, "WHERE WE WENT", 9, bold=True, color=ACCENT)
            y -= 22
            for k, t in enumerate(self.trips[start:start + cols * rows]):
                n = start + k + 1
                r, cidx = divmod(k, cols)
                x = M + cidx * (cw + gap)
                top = y - r * (mh + 62)
                if t["stops"]:
                    img = render_map(trip_map(t), (cw, mh))
                    self.image(img, x, top - mh, cw, mh, quality=88)
                else:
                    self.c.setFillColor(TINT)
                    self.c.rect(x, top - mh, cw, mh, stroke=0, fill=1)
                    self.text(x + cw / 2, top - mh / 2, "No location in these photos", 9, color=MUTED, align="center")
                self.text(x, top - mh - 14, self.fit(f"{n}. {t.get('title', '')}", 10.5, cw, bold=True), 10.5, bold=True)
                a, b = _d(t["start"]).date(), _d(t["end"]).date()
                self.text(x, top - mh - 28, f"{fmt_range(a, b)}  ·  {_nights(t['nights'])}", 9, color=MUTED)
                ev = events(t)
                if ev:
                    self.star(x + 4, top - mh - 39, 4, ACCENT)
                    self.text(x + 12, top - mh - 42, self.fit(", ".join(lbl for _, lbl in ev), 9, cw - 14), 9, color=ACCENT)
            self.footer()

    def trip_page(self, n, t):
        a, b = _d(t["start"]), _d(t["end"])
        y = PAGE_H - M - 6
        self.text(M, y, f"TRIP {n}", 9, bold=True, color=ACCENT)
        y -= 22
        self.text(M, y, self.fit(t.get("title", ""), 18, PAGE_W - 2 * M, bold=True), 18, bold=True)
        y -= 17
        self.text(M, y, f"{fmt_day(a.date())} – {fmt_day(b.date())}  ·  {_nights(t['nights'])}  ·  "
                        f"{count(t['photo_count'], 'photo')} taken", 10, color=MUTED)
        y -= 12

        # What doesn't fit here (many highlights or places, a long story) carries on over the page.
        ev = events(t)
        y = self.highlight_box(t, ev[:4], y)
        more_events = ev[4:]

        # Map, with stops numbered in the order first visited
        num = stop_numbers(t)
        order = sorted(num, key=lambda i: num[i])
        if order:
            img = render_map(trip_map(t), TRIP_MAP_BOX, t.get("map_view"))
            self.image(img, M, y - TRIP_MAP_BOX[1], *TRIP_MAP_BOX, quality=90)
            y -= TRIP_MAP_BOX[1] + 16

        # Itinerary: the places, numbered as on the map
        y = self.itinerary(t, order[:8], num, y) - 4
        more_stops = order[8:]

        by_path = {p["path"]: p for p in t["photos"]}
        sel = [by_path[s] for s in t.get("selected", []) if s in by_path]
        first, rest = sel[:4], sel[4:]

        # The story: as much as leaves a good space for the photos, and at least 8 lines
        lines = self.wrap(t["notes"].strip(), 9, PAGE_W - 2 * M) if (t.get("notes") or "").strip() else []
        fits = max(8, int((y - 44 - (300 if first else 14)) / 12))
        y, lines = self.lines(lines, fits, y)
        if more_stops or more_events or lines:
            self.text(PAGE_W - M, y, "Continued on the next page", 8, color=MUTED, align="right")
            y -= 10

        # Photos: four on the trip's page, then more pages of six if more were chosen
        if first:
            self.photo_grid(first, t, M, 44, PAGE_W - 2 * M, y - 44)
        self.footer()
        while rest or lines or more_stops or more_events:
            y = PAGE_H - M - 6
            self.text(M, y, f"TRIP {n} (CONTINUED)", 9, bold=True, color=ACCENT)
            y -= 20
            self.text(M, y, self.fit(t.get("title", ""), 14, PAGE_W - 2 * M, bold=True), 14, bold=True)
            y -= 16
            if more_events:
                y = self.highlight_box(t, more_events[:20], y)
                more_events = more_events[20:]
            if more_stops and y > 120:
                room = 2 * int((y - 60) / 14)
                y = self.itinerary(t, more_stops[:room], num, y - 6) - 4
                more_stops = more_stops[room:]
            if lines and y > 120:
                y, lines = self.lines(lines, int((y - 60) / 12), y - 6)
            left = y - 44
            fit = 6 if left >= 540 else 4 if left >= 360 else 2 if left >= 180 else 0
            if rest and fit and not (lines or more_stops or more_events):
                self.photo_grid(rest[:fit], t, M, 44, PAGE_W - 2 * M, left, cols=2)
                rest = rest[fit:]
            self.footer()
        self.closeup_pages(n, t)

    def highlight_box(self, t, ev, y):
        """A tinted box of highlights with its top at y. Returns y below it."""
        if not ev:
            return y
        bh = 10 + 15 * len(ev)
        self.c.setFillColor(TINT)
        self.c.roundRect(M, y - bh, PAGE_W - 2 * M, bh, 4, stroke=0, fill=1)
        ly = y - 15
        for ph, label in ev:
            self.star(M + 12, ly + 3.5, 5, ACCENT)
            self.text(M + 24, ly, self.fit(label, 10.5, 260, bold=True), 10.5, bold=True, color=ACCENT)
            when = _d(ph["time"])
            where = _place(t, ph)
            self.text(M + 290, ly, self.fit(f"{fmt_day(when.date())}, {when.strftime('%H:%M')}"
                                           + (f"  ·  {where}" if where else ""), 9, PAGE_W - 2 * M - 300), 9)
            ly -= 15
        return y - bh - 8

    def itinerary(self, t, which, num, y):
        """Places in two columns, numbered as on the map, with dates and nights. Returns y below them."""
        col_w = (PAGE_W - 2 * M) / 2
        for k, i in enumerate(which):
            s = t["stops"][i]
            cx = M + (k % 2) * col_w
            cy = y - (k // 2) * 14
            label = geo.place_label(s.get("place") or {}) or f"{s['lat']:.3f}, {s['lon']:.3f}"
            when = fmt_range(_d(s["first"]).date(), _d(s["last"]).date())
            extra = f" · {_nights(s['nights'])}" if s.get("nights") else ""
            self.text(cx, cy, str(num[i]), 8, bold=True, color=ACCENT)
            # Shorten the place name rather than the dates and nights.
            tail = f"  —  {when}{extra}" + (" · place entered by hand" if trips.typed_place(t) else "")
            room = (2 * col_w if len(which) == 1 else col_w) - 24 - self.width(tail, 8.5)
            self.text(cx + 14, cy, self.fit(label, 8.5, max(room, 40)) + tail, 8.5)
        return y - math.ceil(len(which) / 2) * 14

    def lines(self, lines, most, y):
        """Print up to `most` lines of the story. Returns y below them and the lines left over."""
        for line in lines[:most]:
            self.text(M, y, line, 9)
            y -= 12
        return (y - 4 if lines else y), lines[most:]

    def closeup_pages(self, n, t):
        """Close-up maps of small areas where lots of photos were taken, four to a page."""
        found = closeups(t)
        cw, mh = CLOSEUP_BOX
        for start in range(0, len(found), 4):
            y = PAGE_H - M - 6
            self.text(M, y, f"TRIP {n}: CLOSE-UP MAPS", 9, bold=True, color=ACCENT)
            y -= 20
            self.text(M, y, self.fit(t.get("title", ""), 14, PAGE_W - 2 * M, bold=True), 14, bold=True)
            y -= 14
            self.text(M, y, "Places where we took lots of photos. Each dot is a photo.", 9, color=MUTED)
            y -= 14
            for k, c in enumerate(found[start:start + 4]):
                r, col = divmod(k, 2)
                x = M + col * (cw + 16)
                top = y - r * (mh + 50)
                self.image(render_map(closeup_map(c), CLOSEUP_BOX), x, top - mh, cw, mh, quality=88)
                self.text(x, top - mh - 14, self.fit(closeup_name(t, c), 10.5, cw, bold=True), 10.5, bold=True)
                a, b = _d(c["first"]).date(), _d(c["last"]).date()
                when = fmt_day(a) if a == b else fmt_range(a, b)
                self.text(x, top - mh - 27, f"{c['count']} photos  ·  {when}", 9, color=MUTED)
            self.footer()

    def photo_grid(self, photos, trip, x, y, w, h, cols=None):
        labels = dict((p["path"], label) for p, label in events(trip))
        n = len(photos)
        cols = cols or (1 if n == 1 else 2 if n <= 4 else 3)
        rows = math.ceil(n / cols)
        gap = 10
        cap = 31 if any(caption(trip, p) for p in photos) else 22
        cw = (w - gap * (cols - 1)) / cols
        ch = (h - gap * (rows - 1)) / rows
        for k, p in enumerate(photos):
            r, cidx = divmod(k, cols)
            in_row = min(cols, n - r * cols)
            offset = (cols - in_row) * (cw + gap) / 2  # centre a short last row
            bx = x + offset + cidx * (cw + gap)
            by = y + h - (r + 1) * ch - r * gap
            try:
                # Fill the cell where a modest crop allows it, so photos line up in neat rows.
                img = crop_to(open_upright(p["path"], 1100), (cw, ch - cap), p.get("boxes"), most=0.35)
                ix, iy, iw, ih = self.image(img, bx, by + cap, cw, ch - cap, align_bottom=True)
            except Exception:
                ix, iy, iw, ih = bx, by + cap, cw, ch - cap
                self.c.setStrokeColor(RULE)
                self.c.rect(ix, iy, iw, ih)
                self.text(ix + iw / 2, iy + ih / 2, "Photo could not be opened", 8, color=MUTED, align="center")
            if p["path"] in labels:
                # Make highlighted moments stand out: a coloured frame and a label on the photo.
                c = self.c
                c.setStrokeColor(ACCENT)
                c.setLineWidth(3)
                c.rect(ix, iy, iw, ih, stroke=1, fill=0)
                c.setLineWidth(1)
                text = self.fit(labels[p["path"]], 10, iw - 36, bold=True)
                bw = self.width(text, 10, bold=True) + 30
                c.setFillColor(ACCENT)
                c.rect(ix, iy + ih - 20, bw, 20, stroke=0, fill=1)
                self.star(ix + 11, iy + ih - 9.5, 5, HexColor("#ffffff"))
                self.text(ix + 21, iy + ih - 13.5, text, 10, bold=True, color=HexColor("#ffffff"))
            when = _d(p["time"])
            place = _place(trip, p)
            line1 = f"{fmt_day(when.date())}, {when.strftime('%H:%M')}" + (f"  ·  {place}" if place else "")
            ty = iy - 10
            text = caption(trip, p)
            if text and p["path"] not in labels:
                self.text(ix, ty, self.fit(text, 9, max(iw, 120), bold=True), 9, bold=True)
                ty -= 10
            self.text(ix, ty, self.fit(line1, 8, max(iw, 120)), 8)
            src = os.path.basename(p["path"]) + (f"  ·  {p['camera']}" if p.get("camera") else "")
            if p.get("loc_src") == "timeline":
                src += "  ·  location from Google Timeline"
            elif trips.typed_place(trip):
                src += "  ·  place entered by hand"
            if p.get("time_src") == "name":
                src += "  ·  date from the file name"
            self.text(ix, ty - 9, self.fit(src, 6.5, max(iw, 120)), 6.5, color=MUTED)


TRIP_MAP_BOX = (PAGE_W - 2 * M, 230)
COVER_MAP_BOX = (PAGE_W - 2 * M, 200)
COVER_PHOTO_BOX = (PAGE_W - 2 * M, 250)


def map_px(box):
    # Draw maps at about 170 dpi so they stay sharp in print.
    return int(box[0] * 2.3), int(box[1] * 2.3)


def stop_numbers(t):
    """{stop index: number on the map} for the stops shown, numbered in the order first visited."""
    shown = trips.shown_stops(t)
    return {i: k + 1 for k, i in enumerate(sorted(shown, key=lambda i: t["stops"][i]["first"]))}


def trip_map(t):
    """The whole trip: every stop shown, joined in the order visited."""
    num = stop_numbers(t)
    shown = sorted(num)
    pos = {i: k for k, i in enumerate(shown)}
    route = []
    for i in t.get("route") or []:
        if i in pos and (not route or route[-1] != pos[i]):
            route.append(pos[i])
    return {"points": [(t["stops"][i]["lat"], t["stops"][i]["lon"]) for i in shown], "route": route,
            "labels": [num[i] for i in shown], "max_zoom": 12}


def cover_map(trips_):
    """The first page's map: the whole trip when there's one, else every trip's places, numbered by trip."""
    if len(trips_) == 1:
        return trip_map(trips_[0])
    pts, labels = [], []
    for n, t in enumerate(trips_, 1):
        shown = trips.shown_stops(t)
        if not shown:
            continue
        main = max(shown, key=lambda i: t["stops"][i]["count"])
        for i in shown:
            if i == main or t["stops"][i]["count"] >= 3:
                pts.append((t["stops"][i]["lat"], t["stops"][i]["lon"]))
                labels.append(n)
    return {"points": pts, "labels": labels, "max_zoom": 10}


CLOSEUP_BOX = ((PAGE_W - 2 * M - 16) / 2, 250)


def closeup_map(c):
    return {"points": c["points"], "max_zoom": 17, "dots": True}


def closeups(t):
    """The close-up maps to include for a trip (all found, less those the user turned off)."""
    off = set(t.get("closeups_off") or [])
    return [c for c in trips.closeups(t) if c["key"] not in off]


def closeup_name(t, c):
    name = (t.get("closeup_names") or {}).get(c["key"])
    if name:
        return name
    shown = trips.shown_stops(t)
    if shown:
        s = t["stops"][min(shown, key=lambda i: geo.haversine_km((c["lat"], c["lon"]), (t["stops"][i]["lat"], t["stops"][i]["lon"])))]
        return geo.place_label(s.get("place") or {}, with_country=False) or "A favourite spot"
    return "A favourite spot"


def render_map(spec, box, view=None):
    return maps.render(spec["points"], size=map_px(box), route=spec.get("route"), labels=spec.get("labels"),
                       max_zoom=spec["max_zoom"], view=view, dots=spec.get("dots", False))


def cover_photo(project, trips):
    """The photo for the cover: the one chosen, or the best photo of both of you."""
    chosen = project.get("cover_photo")
    photos = [p for t in trips for p in t["photos"] if p["path"] in set(t.get("selected", []))]
    for p in photos:
        if p["path"] == chosen:
            return p
    if not photos:
        return None
    return max(photos, key=lambda p: p.get("score", 0) + (10 if p.get("w", 0) >= p.get("h", 0) else 0))


def crop_to(img, box, faces=None, most=1.0):
    """Crop an image towards the box's shape without cutting off anyone's face.

    faces are boxes as fractions of the image (x, y, w, h). With no faces the crop
    keeps the lower part of the picture, where people usually are, rather than sky.
    most limits how much of the picture may be cut away (0.35 = at most 35%).
    """
    w, h = img.size
    want = box[0] / box[1]
    faces = [f for f in (faces or []) if len(f) == 4]
    if w / h > want:
        nw = max(int(h * want), int(w * (1 - most)))
        if nw >= w:
            return img
        lo, hi = _keep(faces, 0, w, 0.5)
        left = _place_window(w, nw, lo, hi, 0.5)
        return img.crop((left, 0, left + nw, h))
    nh = max(int(w / want), int(h * (1 - most)))
    if nh >= h:
        return img
    lo, hi = _keep(faces, 1, h, 0.62)
    top = _place_window(h, nh, lo, hi, 0.62)
    return img.crop((0, top, w, top + nh))


def _keep(faces, axis, size, bias):
    """The span (in pixels) the crop should keep: every face plus some body below it."""
    if not faces:
        return None, None
    lo = min(f[axis] for f in faces) * size
    hi = max(f[axis] + f[axis + 2] for f in faces) * size
    if axis == 1:
        # Keep a little headroom above and some shoulders below the faces.
        tall = max(f[3] for f in faces) * size
        lo, hi = lo - tall * 0.4, hi + tall * 1.2
    return max(0, lo), min(size, hi)


def _place_window(size, win, lo, hi, bias):
    if lo is None:
        start = (size - win) * bias
    elif hi - lo >= win:
        start = lo  # faces don't all fit: keep the top of them, so heads aren't cut
    else:
        start = (lo + hi) / 2 - win / 2
    return int(max(0, min(size - win, start)))


def build_pdf(project, out_path):
    maps.start_over()
    Report(project, out_path).build()
    return out_path
