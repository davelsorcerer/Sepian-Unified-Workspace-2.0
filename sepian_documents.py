"""Read text out of documents attached to a chat message.

Plain text and code files are decoded by the caller. This module extracts
text from documents the browser offers through the chat's Document button:

    .pdf   poppler's pdftotext (already used by the Tk app)
    .docx  Word: zipfile + word/document.xml
    .odt   OpenDocument Text: zipfile + content.xml
    .rtf   Rich Text Format: small control-word stripper
    .pptx  PowerPoint: text from each slide in order
    .xlsx  Excel: cell text as tab-separated rows

Only the Python standard library is used, plus the system's pdftotext.
A missing or empty document raises ValueError with a message the chat can
show to the user.
"""

import os
import re
import shutil
import subprocess
import zipfile
import xml.etree.ElementTree as ET

DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".odt", ".rtf", ".pptx", ".xlsx"}

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_S_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_TEXT_NS = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"

_RTF_IGNORED = {
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object",
    "header", "footer", "headerl", "headerr", "footerl", "footerr",
    "listtable", "listoverridetable", "revtbl", "rsidtbl", "generator",
    "xmlnstbl", "themedata", "colorschememapping", "latentstyles",
    "datastore", "fldinst", "pntext", "pntxta", "pntxtb",
}


def is_document_name(name):
    """True when `name` has an extension handled by this module."""
    return os.path.splitext(str(name or ""))[1].lower() in DOCUMENT_EXTENSIONS


def decode_text_bytes(raw):
    """Decode plain text. Raise ValueError for binary bytes."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    if b"\x00" in raw[:8192]:
        raise ValueError("binary")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    return raw.decode("utf-8", errors="replace")


def read_document(path, name=None):
    """Return the text of a supported document file."""
    name = name or os.path.basename(path)
    ext = os.path.splitext(name)[1].lower()
    if ext == ".pdf":
        text = _pdf_text(path)
    elif ext == ".docx":
        text = _docx_text(path)
    elif ext == ".odt":
        text = _odt_text(path)
    elif ext == ".rtf":
        text = _rtf_text(path)
    elif ext == ".pptx":
        text = _pptx_text(path)
    elif ext == ".xlsx":
        text = _xlsx_text(path)
    else:
        raise ValueError("unsupported document type")
    text = text.strip()
    if not text:
        raise ValueError("no readable text found in the file")
    return text


def _pdf_text(path):
    exe = shutil.which("pdftotext")
    if not exe:
        raise RuntimeError(
            "pdftotext is not installed (install poppler-utils)")
    try:
        proc = subprocess.run(
            [exe, "-layout", path, "-"],
            check=False, capture_output=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise RuntimeError("reading the PDF took too long")
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(err or f"pdftotext failed ({proc.returncode})")
    return proc.stdout.decode("utf-8", errors="replace")


def _docx_text(path):
    with zipfile.ZipFile(path) as zf:
        try:
            data = zf.read("word/document.xml")
        except KeyError:
            raise ValueError("not a Word .docx document")
    root = ET.fromstring(data)
    lines = []
    for para in root.iter(_W_NS + "p"):
        parts = []
        for node in para.iter():
            if node.tag == _W_NS + "t":
                if node.text:
                    parts.append(node.text)
            elif node.tag == _W_NS + "tab":
                parts.append("\t")
            elif node.tag in (_W_NS + "br", _W_NS + "cr"):
                parts.append("\n")
        line = "".join(parts).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def _odt_text(path):
    with zipfile.ZipFile(path) as zf:
        try:
            data = zf.read("content.xml")
        except KeyError:
            raise ValueError("not an OpenDocument .odt document")
    root = ET.fromstring(data)
    lines = []
    for el in root.iter():
        if el.tag in (_TEXT_NS + "p", _TEXT_NS + "h"):
            line = _odt_inline(el).strip()
            if line:
                lines.append(line)
    return "\n".join(lines)


def _odt_inline(node):
    parts = []
    if node.text:
        parts.append(node.text)
    for child in node:
        tag = child.tag
        if tag == _TEXT_NS + "s":
            try:
                count = max(1, int(child.get(_TEXT_NS + "c", "1")))
            except ValueError:
                count = 1
            parts.append(" " * count)
        elif tag == _TEXT_NS + "tab":
            parts.append("\t")
        elif tag == _TEXT_NS + "line-break":
            parts.append("\n")
        else:
            parts.append(_odt_inline(child))
        if child.tail:
            parts.append(child.tail)
    return "".join(parts)


def _rtf_text(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    # RTF syntax is 7-bit ASCII with hex escapes; latin-1 keeps bytes intact.
    s = raw.decode("latin-1", errors="replace")
    out = []
    stack = []
    skip = False
    uc = 1
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "{":
            stack.append((skip, uc))
            i += 1
            if s.startswith("\\*", i):
                skip = True
                i += 2
            continue
        if ch == "}":
            if stack:
                skip, uc = stack.pop()
            i += 1
            continue
        if ch != "\\":
            if not skip:
                out.append(ch)
            i += 1
            continue
        i += 1
        if i >= n:
            break
        ch = s[i]
        if ch == "'":
            hexs = s[i + 1:i + 3]
            i += 3
            if not skip and len(hexs) == 2:
                try:
                    out.append(bytes.fromhex(hexs).decode("cp1252", errors="replace"))
                except ValueError:
                    pass
            continue
        if ch in "\\{}":
            if not skip:
                out.append(ch)
            i += 1
            continue
        if ch == "~":
            if not skip:
                out.append(" ")
            i += 1
            continue
        if ch in "\r\n":
            i += 1
            while i < n and s[i] in "\r\n":
                i += 1
            continue
        if ch == "*":
            skip = True
            i += 1
            continue
        if not ch.isalpha():
            i += 1
            continue
        j = i
        while j < n and s[j].isalpha():
            j += 1
        word = s[i:j]
        num = ""
        if j < n and (s[j] == "-" or s[j].isdigit()):
            k = j + 1 if s[j] == "-" else j
            while k < n and s[k].isdigit():
                k += 1
            num = s[j:k]
            j = k
        if j < n and s[j] == " ":
            j += 1
        i = j
        if word in _RTF_IGNORED:
            skip = True
            continue
        if skip:
            continue
        if word in ("par", "line", "sect", "page"):
            out.append("\n")
        elif word == "tab":
            out.append("\t")
        elif word == "u" and num:
            try:
                code = int(num)
                if code < 0:
                    code += 65536
                out.append(chr(code))
            except ValueError:
                pass
            if i < n and s[i] == "?":
                i += 1
        elif word == "uc" and num:
            try:
                uc = int(num)
            except ValueError:
                pass
        elif word == "emdash":
            out.append("\u2014")
        elif word == "endash":
            out.append("\u2013")
        elif word == "bullet":
            out.append("\u2022")
        elif word == "lquote":
            out.append("\u2018")
        elif word == "rquote":
            out.append("\u2019")
        elif word in ("ldblquote", "rdblquote"):
            out.append("\u201c")
    text = "".join(out)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _zip_member_number(name, pattern):
    match = re.search(pattern, name)
    return int(match.group(1)) if match else 0


def _pptx_text(path):
    with zipfile.ZipFile(path) as zf:
        slides = sorted(
            (n for n in zf.namelist()
             if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
            key=lambda n: _zip_member_number(n, r"slide(\d+)\.xml"))
        lines = []
        for index, name in enumerate(slides, 1):
            root = ET.fromstring(zf.read(name))
            texts = []
            for para in root.iter(_A_NS + "p"):
                line = "".join(
                    node.text or "" for node in para.iter(_A_NS + "t")).strip()
                if line:
                    texts.append(line)
            if texts:
                lines.append(f"--- Slide {index} ---")
                lines.extend(texts)
    return "\n".join(lines)


def _xlsx_text(path):
    with zipfile.ZipFile(path) as zf:
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for item in root.iter(_S_NS + "si"):
                shared.append("".join(
                    node.text or "" for node in item.iter(_S_NS + "t")))
        sheets = sorted(
            (n for n in zf.namelist()
             if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
            key=lambda n: _zip_member_number(n, r"sheet(\d+)\.xml"))
        lines = []
        for index, name in enumerate(sheets, 1):
            root = ET.fromstring(zf.read(name))
            rows = []
            for row in root.iter(_S_NS + "row"):
                cells = []
                for cell in row.iter(_S_NS + "c"):
                    kind = cell.get("t") or ""
                    if kind == "inlineStr":
                        value = "".join(
                            node.text or "" for node in cell.iter(_S_NS + "t"))
                    else:
                        node = cell.find(_S_NS + "v")
                        value = (node.text or "") if node is not None else ""
                        if kind == "s":
                            try:
                                value = shared[int(value)]
                            except (ValueError, IndexError):
                                pass
                    cells.append(value)
                while cells and not cells[-1]:
                    cells.pop()
                if any(cells):
                    rows.append("\t".join(cells))
            if rows:
                lines.append(f"--- Sheet {index} ---")
                lines.extend(rows)
    return "\n".join(lines)
