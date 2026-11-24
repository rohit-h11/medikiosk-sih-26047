from __future__ import annotations

from pathlib import Path
from textwrap import wrap

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "reports" / "MediKiosk_Project_Overview.pdf"
W, H = 1600, 900

NAVY = "#0B1F3A"
BLUE = "#1976D2"
TEAL = "#00A896"
MINT = "#DFF7F2"
PALE_BLUE = "#EAF3FF"
YELLOW = "#FFF3DE"
PURPLE = "#F0EAFE"
INK = "#172033"
MUTED = "#5B677A"
WHITE = "#FFFFFF"
LINE = "#D2DFEF"


def font(size: int, bold: bool = False):
    candidates = [
        Path("C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    for candidate in candidates:
        if candidate.exists():
            return ImageFont.truetype(str(candidate), size)
    return ImageFont.load_default()


F_TITLE = font(58, True)
F_SUBTITLE = font(30)
F_HEADER = font(30, True)
F_KICKER = font(20, True)
F_BODY = font(25)
F_SMALL = font(20)
F_CARD_TITLE = font(24, True)
F_CARD_BODY = font(18)
F_FOOTER = font(15)


def text(draw: ImageDraw.ImageDraw, xy, value: str, fill=INK, f=F_BODY, anchor=None):
    draw.text(xy, value, fill=fill, font=f, anchor=anchor)


def wrapped(draw: ImageDraw.ImageDraw, xy, value: str, width: int, fill=INK, f=F_BODY, spacing: int = 8):
    words = value.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if draw.textbbox((0, 0), candidate, font=f)[2] <= width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    x, y = xy
    line_h = draw.textbbox((0, 0), "Ag", font=f)[3] + spacing
    for line in lines:
        draw.text((x, y), line, fill=fill, font=f)
        y += line_h
    return y


def base_slide(title: str, number: int):
    im = Image.new("RGB", (W, H), WHITE)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, W, 74), fill=NAVY)
    text(d, (46, 21), title, fill=WHITE, f=F_HEADER)
    text(d, (W - 48, 25), f"MEDIKIOSK  |  {number:02d}", fill=WHITE, f=F_FOOTER, anchor="ra")
    d.line((48, H - 42, W - 48, H - 42), fill=LINE, width=2)
    text(d, (48, H - 29), "AI-powered multilingual clinical intake for accessible healthcare", fill=MUTED, f=F_FOOTER)
    return im, d


def card(d, box, title, body, fill=PALE_BLUE):
    d.rounded_rectangle(box, radius=18, fill=fill, outline=LINE, width=2)
    x1, y1, x2, y2 = box
    text(d, (x1 + 24, y1 + 22), title, fill=NAVY, f=F_CARD_TITLE)
    wrapped(d, (x1 + 24, y1 + 66), body, x2 - x1 - 48, fill=MUTED, f=F_CARD_BODY, spacing=6)


def title_block(d, kicker, title, subtitle=None):
    text(d, (70, 118), kicker.upper(), fill=TEAL, f=F_KICKER)
    text(d, (70, 165), title, fill=NAVY, f=F_TITLE)
    if subtitle:
        wrapped(d, (70, 238), subtitle, 1450, fill=MUTED, f=F_SMALL, spacing=6)


def make_deck():
    pages = []

    # Cover
    im = Image.new("RGB", (W, H), NAVY)
    d = ImageDraw.Draw(im)
    d.ellipse((1310, 75, 1460, 225), fill=TEAL)
    d.ellipse((1195, 185, 1270, 260), fill=BLUE)
    text(d, (95, 185), "MediKiosk", fill=WHITE, f=font(80, True))
    text(d, (100, 300), "AI-powered multilingual clinical intake", fill=WHITE, f=font(36))
    wrapped(d, (102, 380), "A conversational healthcare kiosk that helps patients share their medical history in their own language and gives clinicians structured, actionable information.", 900, fill="#DDEBFF", f=font(26), spacing=10)
    d.rounded_rectangle((102, 665, 640, 730), radius=22, fill=MINT)
    text(d, (371, 698), "Accessible care through conversation", fill=NAVY, f=font(20, True), anchor="mm")
    text(d, (102, 815), "Project overview  |  Healthcare AI  |  Multilingual patient engagement", fill="#AFC6E5", f=F_FOOTER)
    pages.append(im)

    # Problem
    im, d = base_slide("The Problem", 2)
    title_block(d, "Why it matters", "Healthcare intake is still difficult for many patients", "Traditional forms and language barriers can reduce the quality of information available to clinicians.")
    card(d, (75, 370, 470, 640), "Language barriers", "Patients may be more comfortable speaking an Indian regional language than completing an English form.", MINT)
    card(d, (585, 370, 980, 640), "Incomplete history", "Important symptoms, previous diagnoses, medicines, and lifestyle details can be missed during a short consultation.", PALE_BLUE)
    card(d, (1095, 370, 1490, 640), "Clinical workload", "Doctors spend valuable time converting unstructured patient explanations into a usable clinical summary.", YELLOW)
    pages.append(im)

    # Solution
    im, d = base_slide("The Solution", 3)
    title_block(d, "What MediKiosk does", "A guided, multilingual conversation before the consultation", "The kiosk turns a patient’s voice, text, and documents into structured clinical information.")
    bullets = [
        "Patients speak or type in a supported language.",
        "Speech is transcribed and translated when needed.",
        "The AI asks relevant follow-up questions.",
        "Previous history and clinical knowledge can be retrieved.",
        "A structured summary is prepared for a healthcare professional.",
    ]
    y = 355
    for item in bullets:
        d.ellipse((100, y + 7, 114, y + 21), fill=TEAL)
        text(d, (135, y), item, fill=INK, f=F_BODY)
        y += 66
    d.rounded_rectangle((1115, 320, 1450, 650), radius=28, fill=PALE_BLUE)
    d.ellipse((1240, 365, 1325, 450), fill=BLUE)
    text(d, (1282, 408), "AI", fill=WHITE, f=font(28, True), anchor="mm")
    text(d, (1282, 510), "Patient voice", fill=NAVY, f=font(23, True), anchor="mm")
    text(d, (1282, 555), "↓", fill=MUTED, f=font(24), anchor="mm")
    text(d, (1282, 610), "Clinical insight", fill=NAVY, f=font(23, True), anchor="mm")
    pages.append(im)

    # Journey
    im, d = base_slide("User Journey", 4)
    title_block(d, "How it works", "From patient conversation to clinician-ready summary")
    steps = [
        ("1", "Start", "Choose language and begin speaking or typing."),
        ("2", "Understand", "ASR, translation, and AI interpret the response."),
        ("3", "Explore", "Follow-up questions cover symptoms and history."),
        ("4", "Enrich", "Documents and previous records add context."),
        ("5", "Summarize", "The clinician receives structured information."),
    ]
    xs = [95, 395, 695, 995, 1295]
    for i, ((n, title, body), x) in enumerate(zip(steps, xs)):
        d.ellipse((x, 355, x + 74, 429), fill=TEAL if i % 2 == 0 else BLUE)
        text(d, (x + 37, 392), n, fill=WHITE, f=font(23, True), anchor="mm")
        text(d, (x, 470), title, fill=NAVY, f=F_CARD_TITLE)
        wrapped(d, (x, 515), body, 210, fill=MUTED, f=F_CARD_BODY, spacing=5)
        if i < 4:
            d.line((x + 82, 392, xs[i + 1] - 14, 392), fill="#AFC6E5", width=5)
    d.rounded_rectangle((250, 700, 1350, 760), radius=20, fill=MINT)
    text(d, (800, 730), "Outcome: less repetitive intake work and better-prepared consultations", fill=NAVY, f=font(21, True), anchor="mm")
    pages.append(im)

    # Architecture
    im, d = base_slide("System Overview", 5)
    title_block(d, "Architecture", "A modular platform with local fallbacks and cloud services")
    layers = [
        ("Patient & Doctor Interfaces", "React + TypeScript + Vite", PALE_BLUE),
        ("Application API", "FastAPI + Uvicorn + REST endpoints", MINT),
        ("AI Orchestration", "Dialogue, ASR, translation, OCR, summaries, and RAG", YELLOW),
        ("Data & Storage", "Supabase PostgreSQL + pgvector + Storage + local SQLite", PURPLE),
    ]
    y = 335
    for title, body, fill in layers:
        d.rounded_rectangle((210, y, 1390, y + 92), radius=18, fill=fill, outline=LINE, width=2)
        text(d, (255, y + 26), title, fill=NAVY, f=F_CARD_TITLE)
        text(d, (800, y + 30), body, fill=MUTED, f=F_SMALL)
        y += 118
    text(d, (800, 785), "Designed for resilient operation: provider fallbacks, local persistence, and clear service boundaries.", fill=MUTED, f=F_SMALL, anchor="mm")
    pages.append(im)

    # Integrations
    im, d = base_slide("Technology & Integrations", 6)
    title_block(d, "Key services", "Specialized services across the workflow")
    services = [
        ("Supabase", "Patient data, authentication, documents, and vector retrieval.", PALE_BLUE),
        ("Gemini", "Gemini 3.6 Flash for interview dialogue and cloud OCR.", MINT),
        ("Sarvam AI", "Indian-language speech recognition, translation, and TTS.", PALE_BLUE),
        ("Local models", "SQLite, Whisper, OCR, and embeddings for fallback capability.", YELLOW),
    ]
    for i, (title, body, fill) in enumerate(services):
        col, row = i % 3, i // 3
        x = 75 + col * 510
        y = 330 + row * 180
        card(d, (x, y, x + 440, y + 145), title, body, fill)
    pages.append(im)

    # Use cases
    im, d = base_slide("Use Cases", 7)
    title_block(d, "Where it can help", "Practical applications in accessible healthcare")
    cases = [
        ("Hospital & clinic reception", "Collect patient history before the doctor visit and reduce waiting-room paperwork."),
        ("Rural and multilingual outreach", "Support patients who prefer regional languages or have limited digital literacy."),
        ("Ayurveda and AYUSH workflows", "Capture Prakriti, Vikriti, lifestyle, and traditional health assessment inputs."),
        ("Document-assisted consultations", "Extract information from prescriptions, reports, and handwritten documents."),
    ]
    for i, (title, body) in enumerate(cases):
        col, row = i % 2, i // 2
        x, y = 100 + col * 760, 345 + row * 190
        card(d, (x, y, x + 650, y + 145), title, body, MINT if i % 2 == 0 else PALE_BLUE)
    pages.append(im)

    # Impact
    im, d = base_slide("Expected Impact", 8)
    title_block(d, "Why this project matters", "Better information can lead to better conversations")
    impacts = [
        "Improves patient participation through familiar languages and voice interaction.",
        "Reduces repetitive documentation work for doctors and staff.",
        "Creates a consistent, searchable record of the patient’s history.",
        "Makes advanced AI assistance available within a practical kiosk workflow.",
    ]
    y = 350
    for item in impacts:
        d.ellipse((100, y + 7, 114, y + 21), fill=TEAL)
        wrapped(d, (135, y), item, 850, fill=INK, f=F_BODY, spacing=4)
        y += 84
    d.rounded_rectangle((1130, 320, 1450, 630), radius=26, fill=NAVY)
    text(d, (1290, 390), "MediKiosk", fill=TEAL, f=font(28, True), anchor="mm")
    for label, yy in [("Listen", 470), ("Understand", 525), ("Assist", 580)]:
        text(d, (1290, yy), label, fill=WHITE, f=font(22), anchor="mm")
    text(d, (1290, 690), "Technology in service of care", fill=MUTED, f=F_SMALL, anchor="mm")
    pages.append(im)

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    pages[0].save(OUTPUT, save_all=True, append_images=pages[1:], resolution=120.0)
    print(OUTPUT)


if __name__ == "__main__":
    make_deck()
