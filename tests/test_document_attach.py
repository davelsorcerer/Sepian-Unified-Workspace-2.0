"""Tests for document attachments (PDF, Word, OpenDocument, RTF, PowerPoint, Excel).

Run with: venv/bin/python tests/test_document_attach.py
"""
import os
import sys
import tempfile
import zipfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
        if detail:
            print(f"        {detail}")


from sepian_documents import decode_text_bytes, read_document  # noqa: E402
from sepianai import SepianApp  # noqa: E402


class Fake:
    cfg = {"attach_max_bytes": 30000}

    def __init__(self):
        self._pending_files = []
        self.said = []

    def _say(self, message):
        self.said.append(message)

    def _update_attach_preview(self):
        pass

    def _append_text_file(self, *args, **kwargs):
        return SepianApp._append_text_file(self, *args, **kwargs)


def attach(fake, path):
    return SepianApp._attach_one(fake, path)


tmp = tempfile.mkdtemp(prefix="sepian_doc_test_")

# ---- DOCX ---------------------------------------------------------------
docx_path = os.path.join(tmp, "letter.docx")
with zipfile.ZipFile(docx_path, "w") as zf:
    zf.writestr(
        "word/document.xml",
        '<w:document xmlns:w="http://schemas.openxmlformats.org/'
        'wordprocessingml/2006/main"><w:body>'
        '<w:p><w:r><w:t>Hello </w:t></w:r><w:r><w:t>Word</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Second paragraph</w:t></w:r></w:p>'
        '</w:body></w:document>')
text = read_document(docx_path)
check("DOCX text is extracted",
      "Hello Word" in text and "Second paragraph" in text, repr(text))
fake = Fake()
res = attach(fake, docx_path)
check("DOCX attaches as a document",
      res.get("ok") and res.get("kind") == "document"
      and fake._pending_files
      and fake._pending_files[0]["kind"] == "document"
      and "Hello Word" in fake._pending_files[0]["text"],
      repr(fake._pending_files))

# ---- ODT ----------------------------------------------------------------
odt_path = os.path.join(tmp, "notes.odt")
with zipfile.ZipFile(odt_path, "w") as zf:
    zf.writestr(
        "content.xml",
        '<office:document-content xmlns:office="urn:oasis:names:tc:'
        'opendocument:xmlns:office:1.0" xmlns:text="urn:oasis:names:tc:'
        'opendocument:xmlns:text:1.0"><office:body><office:text>'
        '<text:h>Title</text:h>'
        '<text:p>Open <text:span>Document</text:span> text</text:p>'
        '</office:text></office:body></office:document-content>')
text = read_document(odt_path)
check("ODT text is extracted",
      "Title" in text and "Open Document text" in text, repr(text))
fake = Fake()
res = attach(fake, odt_path)
check("ODT attaches as a document",
      res.get("ok") and fake._pending_files
      and "Open Document text" in fake._pending_files[0]["text"],
      repr(fake.said))

# ---- RTF ----------------------------------------------------------------
rtf_path = os.path.join(tmp, "memo.rtf")
with open(rtf_path, "w", encoding="ascii") as fh:
    fh.write(r"{\rtf1\ansi{\fonttbl{\f0 Arial;}}\f0\pard Hello "
             r"\b bold\b0\par Second line.\par}")
text = read_document(rtf_path)
check("RTF text is extracted",
      "Hello" in text and "Second line." in text, repr(text))

# ---- PowerPoint ---------------------------------------------------------
pptx_path = os.path.join(tmp, "slides.pptx")
with zipfile.ZipFile(pptx_path, "w") as zf:
    ns = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    zf.writestr(
        "ppt/slides/slide1.xml",
        f'<p:sld {ns} xmlns:p="http://schemas.openxmlformats.org/'
        'presentationml/2006/main"><p:cSld><p:spTree><p:sp>'
        '<p:txBody><a:p><a:r><a:t>First slide</a:t></a:r></a:p>'
        '</p:txBody></p:sp></p:spTree></p:cSld></p:sld>')
    zf.writestr(
        "ppt/slides/slide2.xml",
        f'<p:sld {ns} xmlns:p="http://schemas.openxmlformats.org/'
        'presentationml/2006/main"><p:cSld><p:spTree><p:sp>'
        '<p:txBody><a:p><a:r><a:t>Second slide</a:t></a:r></a:p>'
        '</p:txBody></p:sp></p:spTree></p:cSld></p:sld>')
text = read_document(pptx_path)
check("PowerPoint slide text is extracted",
      "Slide 1" in text and "First slide" in text
      and "Slide 2" in text and "Second slide" in text, repr(text))

# ---- Excel --------------------------------------------------------------
xlsx_path = os.path.join(tmp, "sheet.xlsx")
with zipfile.ZipFile(xlsx_path, "w") as zf:
    zf.writestr(
        "xl/sharedStrings.xml",
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<si><t>Name</t></si><si><t>Value</t></si></sst>')
    zf.writestr(
        "xl/worksheets/sheet1.xml",
        '<worksheet xmlns="http://schemas.openxmlformats.org/'
        'spreadsheetml/2006/main"><sheetData>'
        '<row r="1"><c r="A1" t="s"><v>0</v></c>'
        '<c r="B1" t="s"><v>1</v></c></row>'
        '<row r="2"><c r="A2"><v>42</v></c></row>'
        '</sheetData></worksheet>')
text = read_document(xlsx_path)
check("Excel cell text is extracted",
      "Name\tValue" in text and "42" in text, repr(text))

# ---- PDF ----------------------------------------------------------------
def make_pdf(path, words):
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    stream = f"BT /F1 18 Tf 72 720 Td ({words}) Tj ET"
    objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out = "%PDF-1.4\n"
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n{obj}\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n"
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n")
    with open(path, "wb") as fh:
        fh.write(out.encode("ascii"))


pdf_path = os.path.join(tmp, "page.pdf")
make_pdf(pdf_path, "Hello PDF document")
try:
    text = read_document(pdf_path)
    check("PDF text is extracted",
          "Hello PDF document" in text, repr(text))
    fake = Fake()
    res = attach(fake, pdf_path)
    check("PDF attaches as a document",
          res.get("ok") and fake._pending_files
          and "Hello PDF document" in fake._pending_files[0]["text"],
          repr(fake.said))
except RuntimeError as exc:
    print(f"[SKIP] PDF text extraction: {exc}")

# ---- Plain text, binary, old Word ---------------------------------------
check("UTF-16 text decodes",
      decode_text_bytes("Hello UTF-16".encode("utf-16")) == "Hello UTF-16")

txt_path = os.path.join(tmp, "plain.txt")
with open(txt_path, "w", encoding="utf-8") as fh:
    fh.write("Plain text attachment\n")
fake = Fake()
res = attach(fake, txt_path)
check("Plain text still attaches",
      res.get("ok") and res.get("kind") == "file"
      and fake._pending_files
      and fake._pending_files[0]["kind"] == "file",
      repr(fake._pending_files))

bin_path = os.path.join(tmp, "junk.bin")
with open(bin_path, "wb") as fh:
    fh.write(b"PK\x03\x04binary junk\x00\x00")
fake = Fake()
res = attach(fake, bin_path)
check("Unknown binary file is rejected",
      res.get("ok") is False and not fake._pending_files
      and any("binary" in m for m in fake.said), repr(fake.said))

doc_path = os.path.join(tmp, "old.doc")
with open(doc_path, "wb") as fh:
    fh.write(b"old binary word file\x00")
fake = Fake()
res = attach(fake, doc_path)
check("Old .doc file gets a save-as-.docx message",
      res.get("ok") is False and any(".docx" in m for m in fake.said),
      repr(fake.said))

# ---- Web wiring ---------------------------------------------------------
with open(os.path.join(BASE, "web", "index.html"), encoding="utf-8") as fh:
    page = fh.read()
with open(os.path.join(BASE, "web", "app.js"), encoding="utf-8") as fh:
    js = fh.read()
with open(os.path.join(BASE, "sepian_web_app.py"), encoding="utf-8") as fh:
    webapp = fh.read()
check("Chat page has Attach and Document buttons",
      'id="btn-attach"' in page and 'id="btn-document"' in page
      and 'id="document-input"' in page and ".docx" in page)
check("Document button uploads to /api/attach",
      'btn-document' in js and 'document-input' in js
      and 'attachFiles' in js and 'res.ok === false' in js)
check("Web attachment returns the document result",
      "result = self._attach_one(path)" in webapp
      and 'f.get("kind", "file")' in webapp)

if results:
    print(f"\nFAILED: {len(results)} check(s): {results}")
    sys.exit(1)
print("\nAll document attachment checks passed.")
