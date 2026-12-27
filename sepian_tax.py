#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Prepare a simple 2026 federal Form 1040 from W-2 data.

This module holds the parts that do not touch the chat UI:

  * read W-2 text (from a PDF attachment) or structured W-2 boxes
  * check that the information is complete and consistent
  * figure the return for the 2026 tax year
  * fill the official IRS 2026 Form 1040 PDF with pypdf

It supports simple W-2-only returns: filing status single or married filing
jointly, the standard deduction, and no other income, dependents, credits or
itemized deductions.  It prepares a paper-ready return.  It does not send
anything to the IRS.

The figures come from IRS Rev. Proc. 2025-32 and the 2026 Form 1040
instructions (the Tax Table uses the midpoint of each $50 income band).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

TAX_YEAR = 2026
PROJECT_ROOT = Path(__file__).resolve().parent
FORM_TEMPLATE = PROJECT_ROOT / "tax_forms" / "f1040_2026.pdf"

STATUS_LABELS = {
    "single": "Single",
    "married_jointly": "Married filing jointly",
}
STATUS_ALIASES = {
    "single": "single",
    "s": "single",
    "unmarried": "single",
    "married filing jointly": "married_jointly",
    "married jointly": "married_jointly",
    "married_filing_jointly": "married_jointly",
    "married_jointly": "married_jointly",
    "married joint": "married_jointly",
    "mfj": "married_jointly",
    "joint": "married_jointly",
    "jointly": "married_jointly",
}

BASE_STANDARD_DEDUCTION = {
    "single": 16100,
    "married_jointly": 32200,
    "married_separately": 16100,
    "head_of_household": 24150,
    "qualifying_surviving_spouse": 32200,
}
ADDITIONAL_AGED_BLIND = 1650
ADDITIONAL_AGED_BLIND_UNMARRIED = 2050

# Each bracket is (upper limit or None, tax at the start of the bracket, rate).
# The tables are the 2026 section 1(j)(2) tables from Rev. Proc. 2025-32.
BRACKETS_2026 = {
    "married_jointly": [
        (Decimal("24800"), Decimal("0"), Decimal("0.10")),
        (Decimal("100800"), Decimal("2480"), Decimal("0.12")),
        (Decimal("211400"), Decimal("11600"), Decimal("0.22")),
        (Decimal("403550"), Decimal("35932"), Decimal("0.24")),
        (Decimal("512450"), Decimal("82048"), Decimal("0.32")),
        (Decimal("768700"), Decimal("116896"), Decimal("0.35")),
        (None, Decimal("206583.50"), Decimal("0.37")),
    ],
    "head_of_household": [
        (Decimal("17700"), Decimal("0"), Decimal("0.10")),
        (Decimal("67450"), Decimal("1770"), Decimal("0.12")),
        (Decimal("105700"), Decimal("7740"), Decimal("0.22")),
        (Decimal("201750"), Decimal("16155"), Decimal("0.24")),
        (Decimal("256200"), Decimal("39207"), Decimal("0.32")),
        (Decimal("640600"), Decimal("56631"), Decimal("0.35")),
        (None, Decimal("191171"), Decimal("0.37")),
    ],
    "single": [
        (Decimal("12400"), Decimal("0"), Decimal("0.10")),
        (Decimal("50400"), Decimal("1240"), Decimal("0.12")),
        (Decimal("105700"), Decimal("5800"), Decimal("0.22")),
        (Decimal("201775"), Decimal("17966"), Decimal("0.24")),
        (Decimal("256225"), Decimal("41024"), Decimal("0.32")),
        (Decimal("640600"), Decimal("58448"), Decimal("0.35")),
        (None, Decimal("192979.25"), Decimal("0.37")),
    ],
    "married_separately": [
        (Decimal("12400"), Decimal("0"), Decimal("0.10")),
        (Decimal("50400"), Decimal("1240"), Decimal("0.12")),
        (Decimal("105700"), Decimal("5800"), Decimal("0.22")),
        (Decimal("201775"), Decimal("17966"), Decimal("0.24")),
        (Decimal("256225"), Decimal("41024"), Decimal("0.32")),
        (Decimal("384350"), Decimal("58448"), Decimal("0.35")),
        (None, Decimal("103291.75"), Decimal("0.37")),
    ],
}
BRACKETS_2026["qualifying_surviving_spouse"] = BRACKETS_2026["married_jointly"]

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA",
    "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY",
    "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX",
    "UT", "VT", "VA", "WA", "WV", "WI", "WY",
}

P1 = "topmostSubform[0].Page1[0]."
P1_ADDR = P1 + "Address_ReadOrder[0]."
P2 = "topmostSubform[0].Page2[0]."


class TaxError(ValueError):
    """A problem with the tax request that the chat can show to the user."""


class MissingInfo(TaxError):
    """Required taxpayer details are not in the request yet."""

    def __init__(self, fields: Iterable[str], message: str = ""):
        self.fields = list(fields)
        super().__init__(
            message or "More information is needed before I can prepare the return.")


# ----------------------------------------------------------------------
# Money and tax figures
# ----------------------------------------------------------------------

def parse_money(value: Any) -> Optional[Decimal]:
    """Turn a number or a string like "$45,000.00" into Decimal cents."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        amount = value
    elif isinstance(value, (int, float)):
        try:
            amount = Decimal(str(value))
        except InvalidOperation:
            return None
    else:
        text = str(value).strip().replace("$", "").replace(",", "")
        text = text.replace(" ", "").replace("\u00a0", "")
        if not text:
            return None
        negative = text.startswith("(") and text.endswith(")")
        if negative:
            text = text[1:-1]
        if not re.fullmatch(r"-?\d+(?:\.\d+)?", text):
            return None
        try:
            amount = Decimal(text)
        except InvalidOperation:
            return None
        if negative:
            amount = -amount
    if not amount.is_finite():
        return None
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def round_dollars(value: Any) -> int:
    amount = value if isinstance(value, Decimal) else Decimal(str(value))
    return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def format_money(value: Any) -> str:
    amount = value if isinstance(value, Decimal) else Decimal(str(value))
    dollars = round_dollars(amount)
    sign = "-" if dollars < 0 else ""
    return f"{sign}${abs(dollars):,}"


def raw_tax_2026(status: str, taxable: Decimal) -> Decimal:
    """Tax on a taxable income using the 2026 rate schedule."""
    brackets = BRACKETS_2026[status]
    previous = Decimal("0")
    tax = Decimal("0")
    for upper, base, rate in brackets:
        if upper is None or taxable <= upper:
            tax = base + rate * (taxable - previous)
            break
        previous = upper
    if tax < 0:
        return Decimal("0")
    return tax


def tax_2026(status: str, taxable_dollars: int) -> int:
    """Tax for line 16 using the 2026 Tax Table / Tax Computation Worksheet."""
    taxable = int(taxable_dollars)
    if taxable <= 0:
        return 0
    table_status = status
    if table_status == "qualifying_surviving_spouse":
        table_status = "married_jointly"
    if taxable < 100000:
        lower = (taxable // 50) * 50
        midpoint = Decimal(lower) + Decimal("25")
        raw = raw_tax_2026(table_status, midpoint)
    else:
        raw = raw_tax_2026(table_status, Decimal(taxable))
    return int(raw.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def standard_deduction_2026(status: str, you_born_before_1962: bool = False,
                            you_blind: bool = False,
                            spouse_born_before_1962: bool = False,
                            spouse_blind: bool = False) -> int:
    base = BASE_STANDARD_DEDUCTION[status]
    if status in ("single", "head_of_household"):
        each = ADDITIONAL_AGED_BLIND_UNMARRIED
    else:
        each = ADDITIONAL_AGED_BLIND
    extra = int(bool(you_born_before_1962)) + int(bool(you_blind))
    deduction = base + each * extra
    if status in ("married_jointly", "qualifying_surviving_spouse"):
        spouse_extra = (int(bool(spouse_born_before_1962))
                        + int(bool(spouse_blind)))
        deduction += ADDITIONAL_AGED_BLIND * spouse_extra
    return deduction


# ----------------------------------------------------------------------
# Reading W-2s
# ----------------------------------------------------------------------

_LABEL_RES: List[Tuple[str, re.Pattern]] = [
    ("box1", re.compile(r"wages\s*,\s*tips\s*,?\s*other\s+compensation", re.I)),
    ("box2", re.compile(r"federal\s+income\s+tax\s+withheld", re.I)),
    ("box3", re.compile(r"social\s+security\s+wages", re.I)),
    ("box4", re.compile(r"social\s+security\s+tax\s+withheld", re.I)),
    ("box5", re.compile(r"medicare\s+wages\s+and\s+tips", re.I)),
    ("box6", re.compile(r"medicare\s+tax\s+withheld", re.I)),
    ("box7", re.compile(r"social\s+security\s+tips", re.I)),
    ("box8", re.compile(r"allocated\s+tips", re.I)),
    ("box10", re.compile(r"dependent\s+care\s+benefits", re.I)),
    ("box11", re.compile(r"nonqualified\s+plans", re.I)),
    ("box16", re.compile(r"state\s+wages\s*,?\s*tips", re.I)),
    ("box17", re.compile(r"state\s+income\s+tax", re.I)),
]

_MONEY_TOKEN_RE = re.compile(
    r"(?<![\d.,])(?:\$\s*)?(?P<num>-?\d[\d,]*(?:\.\d{1,2})?)(?![\d.,])")
_HEADER_RE = re.compile(
    r"(?i)\bform\s*w[\s\-]?2\b|wage\s+and\s+tax\s+statement")
_BOX1_RE = _LABEL_RES[0][1]

_BOX12_CODES = {
    "A", "B", "C", "D", "E", "F", "G", "H", "J", "K", "L", "M", "N", "P",
    "Q", "R", "S", "T", "V", "W", "Y", "Z", "AA", "BB", "DD", "EE", "FF",
    "GG", "HH",
}


def is_w2_text(text: str) -> bool:
    """True when the text looks like a Form W-2, not some other document."""
    if not text:
        return False
    has_box1 = bool(_BOX1_RE.search(text))
    has_withheld = bool(_LABEL_RES[1][1].search(text))
    has_title = bool(re.search(r"(?i)(?:form\s+w[\s\-]?2|wage\s+and\s+tax\s+statement)", text))
    return (has_box1 and has_withheld) or (has_box1 and has_title)


def _looks_like_amount(token: str) -> bool:
    raw = token.strip()
    if not raw:
        return False
    has_dollar = "$" in raw
    clean = raw.replace("$", "").replace(",", "").strip()
    if "." in clean:
        return True
    if "," in raw or has_dollar:
        return True
    digits = clean.lstrip("-")
    if digits.isdigit() and len(digits) >= 4:
        value = int(digits)
        return not (1900 <= value <= 2100)
    return False


def _money_from_line(segment: str) -> Optional[Decimal]:
    for match in _MONEY_TOKEN_RE.finditer(segment):
        if not _looks_like_amount(match.group(0)):
            continue
        amount = parse_money(match.group("num"))
        if amount is not None:
            return amount
    return None


def _label_matches(lines: List[str]) -> List[List[Tuple[int, int, str]]]:
    found: List[List[Tuple[int, int, str]]] = []
    for line in lines:
        hits: List[Tuple[int, int, str]] = []
        for field, rx in _LABEL_RES:
            for match in rx.finditer(line):
                hits.append((match.start(), match.end(), field))
        hits.sort(key=lambda item: item[0])
        found.append(hits)
    return found


def _extract_box_occurrences(lines: List[str]) -> Dict[str, List[Decimal]]:
    """Read each box value. Handles value on the same line or the next line."""
    label_map = _label_matches(lines)
    values: Dict[str, List[Decimal]] = {field: [] for field, _ in _LABEL_RES}
    for index, line in enumerate(lines):
        hits = label_map[index]
        for position, (start, end, field) in enumerate(hits):
            next_start = hits[position + 1][0] if position + 1 < len(hits) else len(line)
            amount = _money_from_line(line[end:next_start])
            if amount is None:
                # The usual form layout puts the amount on the next line.
                next_line = None
                for candidate in lines[index + 1:]:
                    if candidate.strip():
                        next_line = candidate
                        break
                if next_line is not None:
                    tokens = []
                    for match in _MONEY_TOKEN_RE.finditer(next_line):
                        if not _looks_like_amount(match.group(0)):
                            continue
                        token_amount = parse_money(match.group("num"))
                        if token_amount is not None:
                            tokens.append((match.start(), token_amount))
                    if tokens:
                        # Pick the amount in the same column as the label.
                        _, amount = min(tokens, key=lambda item: abs(item[0] - start))
            if amount is not None:
                values[field].append(amount)
    return values


def _split_w2_blocks(text: str) -> List[List[str]]:
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    raw = raw.replace("\x0c", "\n")
    lines = [line.expandtabs(4).rstrip() for line in raw.split("\n")]
    if not any(_BOX1_RE.search(line) for line in lines):
        return []
    blocks: List[List[str]] = []
    current: List[str] = []
    for line in lines:
        if _HEADER_RE.search(line) and current and any(
                _BOX1_RE.search(item) for item in current):
            blocks.append(current)
            current = [line]
        else:
            current.append(line)
    if current:
        blocks.append(current)
    if not blocks:
        blocks = [lines]
    if not any(any(_BOX1_RE.search(line) for line in block)
               for block in blocks):
        blocks = [lines]

    # A block may contain more than one copy without a repeated header.
    # Split at later box 1 lines; the first piece keeps the header details.
    result: List[List[str]] = []
    for block in blocks:
        anchors = [i for i, line in enumerate(block)
                   if _BOX1_RE.search(line)]
        if len(anchors) <= 1:
            if anchors:
                result.append(block)
            continue
        # Keep the header lines (worker name, SSN, employer, year) with
        # every copy, so a second copy can be recognised as a duplicate.
        header = block[:anchors[0]]
        starts = sorted(set([0] + anchors[1:]))
        for pos, start in enumerate(starts):
            end = starts[pos + 1] if pos + 1 < len(starts) else len(block)
            piece = block[start:end]
            if start > 0 and header:
                piece = header + piece
            if any(_BOX1_RE.search(line) for line in piece):
                result.append(piece)
    return result


def _extract_ssn(block_text: str) -> Tuple[Optional[str], bool, Optional[str]]:
    """Return (9-digit SSN or None, masked?, last 4 digits or None)."""
    full = re.search(r"(?<!\d)(\d{3})[-\s](\d{2})[-\s](\d{4})(?!\d)",
                     block_text)
    if full:
        digits = "".join(full.groups())
        return digits, False, digits[-4:]
    full = re.search(
        r"(?i)(?:employee'?s\s+social\s+security\s+number|social\s+security\s+number|employee\s+ssn)"
        r"[^\d\n]{0,30}(\d{9})(?!\d)", block_text)
    if full:
        digits = full.group(1)
        return digits, False, digits[-4:]
    masked = re.search(
        r"(?i)(?:employee'?s\s+social\s+security\s+number|social\s+security\s+number|employee\s+ssn)"
        r"[^\dXx*\n]{0,30}([Xx*]{3}[-\s][Xx*]{2}[-\s]\d{4})", block_text)
    if not masked:
        masked = re.search(r"\b[Xx*]{3}-[Xx*]{2}-(\d{4})\b", block_text)
    if masked:
        digits = re.search(r"(\d{4})\D*$", masked.group(0))
        return None, True, digits.group(1) if digits else None
    return None, False, None


def _extract_ein(block_text: str) -> Optional[str]:
    match = re.search(r"(?<!\d)(\d{2})-(\d{7})(?!\d)", block_text)
    if match:
        return "".join(match.groups())
    match = re.search(
        r"(?i)(?:employer\s+identification\s+number|EIN)[^\d\n]{0,20}(\d{9})(?!\d)",
        block_text)
    return match.group(1) if match else None


def _extract_tax_year(block_text: str, lines: List[str]) -> Optional[int]:
    patterns = [
        r"(?i)form\s+w[\s\-]?2[^\n]{0,80}?(20\d{2})",
        r"(?i)wage\s+and\s+tax\s+statement[^\n]{0,80}?(20\d{2})",
        r"(?i)(?:tax\s+year|for\s+(?:the\s+)?year)[^\d\n]{0,15}(20\d{2})",
    ]
    for pattern in patterns:
        match = re.search(pattern, block_text)
        if match:
            return int(match.group(1))
    head = "\n".join(lines[:6])
    for match in re.finditer(r"\b(20[2-9]\d)\b", head):
        return int(match.group(1))
    return None


def _extract_control_number(block_text: str) -> Optional[str]:
    match = re.search(
        r"(?i)control\s+number[^\w\n]{0,12}([A-Za-z0-9][A-Za-z0-9\-]{0,30})",
        block_text)
    return match.group(1) if match else None


def _value_after_label(lines: List[str], label_rx: re.Pattern) -> Optional[str]:
    stop_words = re.compile(
        r"(?i)^(?:box|form|employee|employer|social|wages|federal|state|"
        r"control|address|city|zip|copy|OMB|department)\b")
    boilerplate = re.compile(
        r"(?i)^(?:address|and\s+zip|zip|city|state|apt|suite|unit|see\s+instructions|"
        r"social\s+security|employee|employer)\b")
    for index, line in enumerate(lines):
        match = label_rx.search(line)
        if not match:
            continue
        tail = line[match.end():].strip(" :-,|")
        if tail and not re.fullmatch(r"[\d\-\s]+", tail):
            if not boilerplate.search(tail) and not re.search(
                    r"(?i)\b(?:address|zip\s+code|city|state|box\s+1)\b", tail):
                return re.split(r"\s{2,}", tail)[0].strip()[:100] or None
        for candidate in lines[index + 1:index + 3]:
            text = candidate.strip()
            if not text:
                continue
            if stop_words.search(text) or boilerplate.search(text):
                break
            return text[:100]
    return None


def _box12_codes(block_text: str) -> List[str]:
    codes = set()
    for match in re.finditer(
            r"(?im)(?:\b12[a-d]?\b|\bbox\s*12[a-d]?\b)[^\n]{0,30}?\b([A-Z]{1,2})\b",
            block_text):
        code = match.group(1).upper()
        if code in _BOX12_CODES:
            codes.add(code)
    return sorted(codes)


def _w2_warnings(record: Dict[str, Any]) -> List[str]:
    warnings: List[str] = []
    employer = record.get("employer_name") or "A W-2"
    if record.get("employee_ssn_masked"):
        warnings.append(
            f"{employer}: the employee Social Security number is masked or missing. Check it matches the taxpayer.")
    box7 = record.get("box7") or Decimal("0")
    box8 = record.get("box8") or Decimal("0")
    if box7 or box8:
        warnings.append(
            f"{employer}: boxes 7/8 show tip amounts. This simple return uses box 1 only; check tip reporting.")
    box10 = record.get("box10") or Decimal("0")
    if box10:
        warnings.append(
            f"{employer}: box 10 shows dependent care benefits. Form 2441 may be needed; this simple return does not include it.")
    box11 = record.get("box11") or Decimal("0")
    if box11:
        warnings.append(
            f"{employer}: box 11 shows nonqualified plans. Review that amount with a tax preparer.")
    if "W" in (record.get("box12_codes") or []):
        warnings.append(
            f"{employer}: box 12 code W shows an HSA amount. Form 8889 may be needed; this simple return does not include it.")
    if record.get("state_boxes"):
        warnings.append(
            f"{employer}: state or local tax boxes are present. This tool prepares the federal return only.")
    return warnings


def _record_from_block(lines: List[str], source: str,
                       values: Dict[str, List[Decimal]]) -> List[Dict[str, Any]]:
    box1_values = values.get("box1") or []
    if not box1_values:
        return []
    count = len(box1_values)

    def pick(field: str) -> Optional[Decimal]:
        items = values.get(field) or []
        if not items:
            return None
        if len(items) == count:
            return items
        return items  # handled below

    def one(field: str, index: int) -> Optional[Decimal]:
        items = values.get(field) or []
        if not items:
            return None
        if len(items) == count:
            return items[index]
        return items[index] if index < len(items) else None

    block_text = "\n".join(lines)
    ssn, masked, last4 = _extract_ssn(block_text)
    ein = _extract_ein(block_text)
    year = _extract_tax_year(block_text, lines)
    control = _extract_control_number(block_text)
    employee_name = _value_after_label(
        lines, re.compile(r"(?i)employee'?s\s+name", re.I))
    employer_name = _value_after_label(
        lines, re.compile(r"(?i)employer'?s\s+name", re.I))
    codes = _box12_codes(block_text)
    state_present = bool((values.get("box16") or []) or (values.get("box17") or []))

    records: List[Dict[str, Any]] = []
    for index in range(count):
        record: Dict[str, Any] = {
            "tax_year": year,
            "employee_ssn": ssn,
            "employee_ssn_masked": masked,
            "employee_ssn_last4": last4,
            "employee_name": employee_name,
            "employer_name": employer_name,
            "employer_ein": ein,
            "control_number": control,
            "box1": box1_values[index],
            "box2": one("box2", index) or Decimal("0.00"),
            "box3": one("box3", index),
            "box4": one("box4", index),
            "box5": one("box5", index),
            "box6": one("box6", index),
            "box7": one("box7", index),
            "box8": one("box8", index),
            "box10": one("box10", index),
            "box11": one("box11", index),
            "box12_codes": codes,
            "box16": one("box16", index),
            "box17": one("box17", index),
            "state_boxes": state_present,
            "source": source,
        }
        record["warnings"] = _w2_warnings(record)
        records.append(record)
    return records


def parse_w2_text(text: str, source: str = "attachment") -> Tuple[List[Dict[str, Any]], List[str]]:
    """Parse all W-2 copies in a block of text.

    Returns (records, notes).  Duplicate copies are left in place; use
    dedupe_w2_records() after adding structured W-2s.
    """
    notes: List[str] = []
    records: List[Dict[str, Any]] = []
    blocks = _split_w2_blocks(text)
    if not blocks:
        return [], ["No W-2 box 1 label was found in the text."]
    for block in blocks:
        values = _extract_box_occurrences(block)
        parsed = _record_from_block(block, source, values)
        if not parsed:
            continue
        if len(parsed) > 1:
            notes.append(
                f"{source}: found more than one W-2 layout in one block; check the amounts.")
        records.extend(parsed)
    if not records:
        notes.append(f"{source}: no W-2 wages (box 1) could be read.")
    return records, notes


def _bool_value(value: Any, label: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("yes", "y", "true", "1", "on"):
        return True
    if text in ("no", "n", "false", "0", "off"):
        return False
    raise TaxError(f"I need a yes or no for {label}.")


def _digits(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))


def normalize_ssn(value: Any, label: str = "Social Security number") -> str:
    digits = _digits(value)
    if "-" in str(value or "") and not re.fullmatch(
            r"\d{3}-\d{2}-\d{4}|\d{3} \d{2} \d{4}|\d{9}", str(value).strip()):
        raise TaxError(f"The {label} must have 9 digits.")
    if len(digits) != 9:
        raise TaxError(f"The {label} must have 9 digits.")
    if digits == "000000000" or len(set(digits)) == 1:
        raise TaxError(f"The {label} is not valid. Check it and try again.")
    area = int(digits[:3])
    if area == 666 or area >= 900:
        raise TaxError(f"The {label} has an invalid area number. Check it and try again.")
    if digits[3:5] == "00" or digits[5:] == "0000":
        raise TaxError(f"The {label} is not valid. Check it and try again.")
    return digits


def _clean_text(value: Any, limit: int = 100) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or "")).strip()
    return text[:limit]


def normalize_w2_record(raw: Any, source: str = "provided") -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Normalize a structured W-2 dict supplied by Adam (for photo W-2s)."""
    notes: List[str] = []
    if not isinstance(raw, dict):
        return None, ["A supplied W-2 entry is not a set of box values."]

    def pick(*names: str) -> Any:
        for name in names:
            if name in raw and raw[name] not in (None, ""):
                return raw[name]
        return None

    box1 = parse_money(pick("box1", "wages", "wages_box1", "box_1", "1"))
    if box1 is None:
        notes.append("A supplied W-2 is missing box 1 wages; it was skipped.")
        return None, notes
    box2 = parse_money(pick("box2", "federal_withheld", "federal_income_tax_withheld",
                            "federal_tax_withheld", "box_2", "2"))
    if box2 is None:
        box2 = Decimal("0.00")

    ssn_raw = pick("ssn", "employee_ssn", "social_security_number")
    employee_ssn = None
    masked = False
    last4 = None
    if ssn_raw:
        ssn_text = str(ssn_raw).strip()
        if re.search(r"[Xx*]", ssn_text):
            masked = True
            match = re.search(r"(\d{4})\D*$", ssn_text)
            last4 = match.group(1) if match else None
        else:
            try:
                employee_ssn = normalize_ssn(ssn_text, "employee Social Security number")
                last4 = employee_ssn[-4:]
            except TaxError as exc:
                notes.append(str(exc))

    year_raw = pick("tax_year", "year", "form_year")
    tax_year = None
    if year_raw not in (None, ""):
        match = re.search(r"20\d{2}", str(year_raw))
        if match:
            tax_year = int(match.group(0))

    codes_raw = pick("box12_codes", "box12", "codes")
    codes: List[str] = []
    if isinstance(codes_raw, (list, tuple)):
        codes = [str(code).strip().upper() for code in codes_raw if str(code).strip()]
    elif codes_raw:
        codes = [code for code in re.findall(r"\b[A-Za-z]{1,2}\b", str(codes_raw))
                 if code.upper() in _BOX12_CODES]
        codes = [code.upper() for code in codes]

    ein_raw = pick("ein", "employer_ein")
    ein = _digits(ein_raw) if ein_raw else None
    if ein and len(ein) != 9:
        ein = None

    state16 = parse_money(pick("box16", "state_wages"))
    state17 = parse_money(pick("box17", "state_tax", "state_income_tax"))

    record: Dict[str, Any] = {
        "tax_year": tax_year,
        "employee_ssn": employee_ssn,
        "employee_ssn_masked": masked,
        "employee_ssn_last4": last4,
        "employee_name": _clean_text(pick("employee_name", "name"), 100) or None,
        "employer_name": _clean_text(pick("employer", "employer_name"), 100) or None,
        "employer_ein": ein,
        "control_number": _clean_text(pick("control_number"), 40) or None,
        "box1": box1,
        "box2": box2,
        "box3": parse_money(pick("box3")),
        "box4": parse_money(pick("box4")),
        "box5": parse_money(pick("box5")),
        "box6": parse_money(pick("box6")),
        "box7": parse_money(pick("box7")),
        "box8": parse_money(pick("box8")),
        "box10": parse_money(pick("box10")),
        "box11": parse_money(pick("box11")),
        "box12_codes": sorted(set(codes)),
        "box16": state16,
        "box17": state17,
        "state_boxes": bool(state16 or state17),
        "source": source,
    }
    record["warnings"] = _w2_warnings(record)
    return record, notes


def _employer_key(record: Dict[str, Any]) -> str:
    ein = record.get("employer_ein")
    if ein:
        return "ein:" + str(ein)
    name = re.sub(r"[^a-z0-9]+", "", str(record.get("employer_name") or "").lower())
    return ("name:" + name) if name else ""


def _ssn_key(record: Dict[str, Any]) -> str:
    if record.get("employee_ssn"):
        return str(record["employee_ssn"])[-4:]
    if record.get("employee_ssn_last4"):
        return str(record["employee_ssn_last4"])
    return ""


def dedupe_w2_records(records: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    """Drop duplicate copies of the same W-2 (for example Copy B and Copy C)."""
    unique: List[Dict[str, Any]] = []
    duplicates = 0
    for record in records:
        employer = _employer_key(record)
        last4 = _ssn_key(record)
        duplicate = False
        for kept in unique:
            if (kept.get("tax_year") != record.get("tax_year")
                    or kept.get("box1") != record.get("box1")
                    or kept.get("box2") != record.get("box2")):
                continue
            kept_employer = _employer_key(kept)
            kept_last4 = _ssn_key(kept)
            if last4 and kept_last4 and last4 != kept_last4:
                continue
            # Same employer (EIN or name), or one side simply did not read it.
            employer_matches = (
                not employer or not kept_employer
                or employer == kept_employer
                or (employer.startswith("name:") and kept_employer.startswith("name:")
                    and employer == kept_employer)
            )
            if employer_matches:
                duplicate = True
                break
        if duplicate:
            duplicates += 1
            continue
        unique.append(record)
    return unique, duplicates


def collect_w2s(args: Dict[str, Any], attachments: Iterable[Tuple[str, str]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Parse W-2s from explicit arguments and attached documents."""
    args = args if isinstance(args, dict) else {}
    records: List[Dict[str, Any]] = []
    notes: List[str] = []

    explicit_texts: List[Tuple[str, str]] = []
    raw_text = args.get("w2_text") or args.get("w2_texts")
    if isinstance(raw_text, str):
        explicit_texts.append(("provided W-2 text", raw_text))
    elif isinstance(raw_text, (list, tuple)):
        for index, item in enumerate(raw_text, 1):
            if isinstance(item, str) and item.strip():
                explicit_texts.append((f"provided W-2 text {index}", item))
    for name, text in explicit_texts:
        if not is_w2_text(text):
            notes.append(f"{name}: this does not look like a Form W-2; skipped.")
            continue
        parsed, text_notes = parse_w2_text(text, name)
        records.extend(parsed)
        notes.extend(text_notes)

    for name, text in attachments or []:
        if not is_w2_text(text):
            continue
        parsed, text_notes = parse_w2_text(text, name)
        records.extend(parsed)
        notes.extend(text_notes)

    structured = (args.get("w2s") or args.get("w2_records")
                  or args.get("w2"))
    if isinstance(structured, str):
        try:
            structured = json.loads(structured)
        except Exception:
            notes.append("args.w2s was not valid JSON and was skipped.")
            structured = None
    if isinstance(structured, dict):
        structured = [structured]
    if isinstance(structured, (list, tuple)):
        for index, item in enumerate(structured, 1):
            record, item_notes = normalize_w2_record(item, f"provided W-2 {index}")
            notes.extend(item_notes)
            if record:
                records.append(record)

    if not records:
        raise TaxError(
            "No readable W-2 was found. Attach the W-2 PDF or text to the chat, "
            "or pass the boxes in args.w2s.")

    years = sorted({r.get("tax_year") for r in records if r.get("tax_year")})
    wrong_years = [year for year in years if int(year) != TAX_YEAR]
    if wrong_years:
        listed = ", ".join(str(year) for year in wrong_years)
        raise TaxError(
            f"The W-2 is for tax year {listed}. This tool can only prepare a "
            f"{TAX_YEAR} federal return.")
    if not years:
        notes.append(
            f"The W-2 does not show its tax year. Check that it is for {TAX_YEAR}.")

    unique, duplicates = dedupe_w2_records(records)
    if duplicates:
        notes.append(
            f"Ignored {duplicates} duplicate W-2 cop"
            f"{'y' if duplicates == 1 else 'ies'} with the same boxes.")
    return unique, notes


# ----------------------------------------------------------------------
# Building the return
# ----------------------------------------------------------------------

def _normalize_status(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip().lower().replace("_", " ")
    text = re.sub(r"\s+", " ", text)
    return STATUS_ALIASES.get(text)


def _need_text(args: Dict[str, Any], key: str, label: str, limit: int = 100) -> str:
    value = _clean_text(args.get(key), limit)
    if not value:
        raise MissingInfo([label])
    return value


def _need_yes_no(args: Dict[str, Any], key: str, label: str) -> bool:
    if args.get(key) in (None, ""):
        raise MissingInfo([label])
    return _bool_value(args.get(key), label)


def build_return(args: Dict[str, Any], records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Validate the taxpayer details and figure the 2026 federal return."""
    args = args if isinstance(args, dict) else {}
    if args.get("dependents") or args.get("credits") or args.get("itemized_deductions"):
        raise TaxError(
            "This simple return tool does not support dependents, credits, or "
            "itemized deductions. Use an IRS-authorized tax preparer for those.")

    if str(args.get("tax_year") or TAX_YEAR).strip() not in ("2026", ""):
        raise TaxError(
            f"This tool prepares only tax year {TAX_YEAR} federal returns.")
    if args.get("tax_year") not in (None, "", 2026, "2026"):
        raise TaxError(f"This tool prepares only tax year {TAX_YEAR} federal returns.")

    status_raw = args.get("filing_status") or args.get("status")
    early_missing: List[str] = []
    if not str(status_raw or "").strip():
        early_missing.append("filing status (single or married filing jointly)")
        status = None
    else:
        status = _normalize_status(status_raw)
        if status is None:
            raise TaxError(
                "This tool supports only single or married filing jointly returns. "
                "For another filing status, use an IRS-authorized tax preparer.")

    if args.get("can_be_claimed") in (True, "true", "yes", 1, "1"):
        raise TaxError(
            "This simple return does not support a taxpayer who can be claimed "
            "as someone else's dependent. Use an IRS-authorized tax preparer.")

    # Auto-fill the taxpayer SSN when there is one clear full SSN on the W-2s.
    ssn_values = {r.get("employee_ssn") for r in records if r.get("employee_ssn")}
    auto_ssn = None
    if len(ssn_values) == 1 and not args.get("ssn"):
        auto_ssn = next(iter(ssn_values))

    missing: List[str] = list(early_missing)
    labels = {
        "first_name": "your first name",
        "last_name": "your last name",
        "ssn": "your Social Security number (9 digits)",
        "street": "your street address",
        "city": "your city",
        "state": "your state (2 letters)",
        "zip": "your ZIP code",
        "digital_asset": "whether you had digital asset transactions in 2026 (yes or no)",
        "spouse_first_name": "your spouse's first name",
        "spouse_last_name": "your spouse's last name",
        "spouse_ssn": "your spouse's Social Security number (9 digits)",
    }
    values: Dict[str, Any] = {}

    def need(key: str) -> Any:
        fallback = auto_ssn if key == "ssn" else None
        raw = args.get(key, fallback)
        if raw in (None, ""):
            missing.append(labels[key])
            return None
        return raw

    values["first_name"] = need("first_name")
    values["last_name"] = need("last_name")
    values["ssn"] = need("ssn")
    values["street"] = args.get("street") or args.get("address") or need("street")
    if not values.get("street"):
        if labels["street"] not in missing:
            missing.append(labels["street"])
    values["city"] = need("city")
    values["state"] = need("state")
    values["zip"] = args.get("zip") or args.get("zip_code") or need("zip")
    if not values.get("zip") and labels["zip"] not in missing:
        missing.append(labels["zip"])
    if args.get("digital_asset") in (None, ""):
        missing.append(labels["digital_asset"])
    if status == "married_jointly":
        values["spouse_first_name"] = need("spouse_first_name")
        values["spouse_last_name"] = need("spouse_last_name")
        values["spouse_ssn"] = need("spouse_ssn")
    if missing:
        raise MissingInfo(missing)
    if status is None:
        raise TaxError("Please give the filing status.")

    # Validate the values now that we know nothing is missing.
    info: Dict[str, Any] = {
        "status": status,
        "first_name": _clean_text(values["first_name"], 50),
        "middle_initial": _clean_text(args.get("middle_initial"), 1).replace(".", ""),
        "last_name": _clean_text(values["last_name"], 50),
        "ssn": normalize_ssn(values["ssn"]),
    }
    if not info["first_name"] or not info["last_name"]:
        raise TaxError("Please give your first and last name.")
    info["street"] = _clean_text(values["street"], 120)
    info["apt"] = _clean_text(args.get("apt") or args.get("apartment"), 20)
    info["city"] = _clean_text(values["city"], 60)
    info["state"] = _clean_text(values["state"], 2).upper()
    if info["state"] not in US_STATES:
        raise TaxError(
            "The state must be a two-letter US state code, such as VT or CA.")
    zip_text = re.sub(r"\s+", "", str(values["zip"]))
    if re.fullmatch(r"\d{9}", zip_text):
        zip_text = zip_text[:5] + "-" + zip_text[5:]
    if not re.fullmatch(r"\d{5}(?:-\d{4})?", zip_text):
        raise TaxError("The ZIP code must be 5 digits, or ZIP+4 like 05482-1234.")
    info["zip"] = zip_text
    info["digital_asset"] = _bool_value(args.get("digital_asset"), "digital asset transactions")
    if info["digital_asset"]:
        raise TaxError(
            "This simple return does not support digital asset transactions. "
            "Use an IRS-authorized tax preparer for that return.")
    info["us_citizen"] = (_bool_value(args.get("us_citizen", True), "citizenship")
                          if args.get("us_citizen") not in (None, "") else True)
    info["you_born_before_1962"] = (
        _bool_value(args.get("you_born_before_1962", False), "age")
        if args.get("you_born_before_1962") not in (None, "") else False)
    info["you_blind"] = (
        _bool_value(args.get("you_blind", False), "blindness")
        if args.get("you_blind") not in (None, "") else False)
    if status == "married_jointly":
        info["spouse_first_name"] = _clean_text(values["spouse_first_name"], 50)
        info["spouse_middle_initial"] = _clean_text(
            args.get("spouse_middle_initial"), 1).replace(".", "")
        info["spouse_last_name"] = _clean_text(values["spouse_last_name"], 50)
        info["spouse_ssn"] = normalize_ssn(values["spouse_ssn"], "spouse's Social Security number")
        if info["spouse_ssn"] == info["ssn"]:
            raise TaxError("The spouse's Social Security number must be different from yours.")
        info["spouse_us_citizen"] = (
            _bool_value(args.get("spouse_us_citizen", True), "spouse citizenship")
            if args.get("spouse_us_citizen") not in (None, "") else True)
        info["spouse_born_before_1962"] = (
            _bool_value(args.get("spouse_born_before_1962", False), "spouse age")
            if args.get("spouse_born_before_1962") not in (None, "") else False)
        info["spouse_blind"] = (
            _bool_value(args.get("spouse_blind", False), "spouse blindness")
            if args.get("spouse_blind") not in (None, "") else False)
    else:
        info["spouse_first_name"] = ""
        info["spouse_middle_initial"] = ""
        info["spouse_last_name"] = ""
        info["spouse_ssn"] = ""
        info["spouse_us_citizen"] = True
        info["spouse_born_before_1962"] = False
        info["spouse_blind"] = False

    info["occupation"] = _clean_text(args.get("occupation"), 50)
    info["spouse_occupation"] = _clean_text(args.get("spouse_occupation"), 50)
    info["phone"] = _clean_text(args.get("phone"), 30)
    info["email"] = _clean_text(args.get("email"), 100)
    info["ip_pin"] = _digits(args.get("ip_pin")) if args.get("ip_pin") else ""
    info["spouse_ip_pin"] = _digits(args.get("spouse_ip_pin")) if args.get("spouse_ip_pin") else ""
    for name, pin in (("ip_pin", info["ip_pin"]), ("spouse_ip_pin", info["spouse_ip_pin"])):
        if pin and not re.fullmatch(r"\d{6}", pin):
            raise TaxError("An Identity Protection PIN must be 6 digits.")

    # Check W-2 SSNs against the taxpayer(s).
    allowed_ssns = {info["ssn"]}
    if status == "married_jointly":
        allowed_ssns.add(info["spouse_ssn"])
    for record in records:
        employee_ssn = record.get("employee_ssn")
        if employee_ssn and employee_ssn not in allowed_ssns:
            raise TaxError(
                "One W-2 has a different Social Security number (ending "
                f"{employee_ssn[-4:]}). Check that it belongs to you"
                + (" or your spouse." if status == "married_jointly" else "."))

    estimated = parse_money(args.get("estimated_tax_payments", 0))
    if estimated is None:
        raise TaxError("The estimated tax payments amount is not a valid number.")
    if estimated < 0:
        raise TaxError("The estimated tax payments amount cannot be negative.")
    estimated_dollars = round_dollars(estimated)

    direct_deposit = None
    dd_raw = args.get("direct_deposit")
    if isinstance(dd_raw, dict):
        routing_raw = dd_raw.get("routing_number") or dd_raw.get("routing")
        account_raw = dd_raw.get("account_number") or dd_raw.get("account")
        type_raw = dd_raw.get("account_type") or dd_raw.get("type")
    elif any(args.get(k) for k in ("routing_number", "account_number", "account_type")):
        routing_raw = args.get("routing_number")
        account_raw = args.get("account_number")
        type_raw = args.get("account_type")
    else:
        routing_raw = account_raw = type_raw = None
    if routing_raw or account_raw or type_raw:
        if not (routing_raw and account_raw and type_raw):
            raise TaxError(
                "Direct deposit needs a routing number, account number, and account "
                "type (checking or savings).")
        routing = _digits(routing_raw)
        account = _digits(account_raw)
        if len(routing) != 9 or routing != str(routing_raw).strip():
            raise TaxError("The bank routing number must be 9 digits.")
        if not (4 <= len(account) <= 17) or account != str(account_raw).strip():
            raise TaxError("The bank account number must be 4 to 17 digits.")
        # ABA routing checksum.
        weights = [3, 7, 1] * 3
        total = sum(int(digit) * weight for digit, weight in zip(routing, weights))
        if total % 10 != 0:
            raise TaxError("The bank routing number failed its check digit test. Check it.")
        acct_type = str(type_raw).strip().lower()
        if acct_type not in ("checking", "savings"):
            raise TaxError("The account type must be checking or savings.")
        direct_deposit = {
            "routing_number": routing,
            "account_number": account,
            "account_type": acct_type,
        }

    wages = sum((r["box1"] for r in records), Decimal("0.00"))
    withheld = sum((r["box2"] for r in records), Decimal("0.00"))
    line_1a = round_dollars(wages)
    line_25a = round_dollars(withheld)
    deduction = standard_deduction_2026(
        status,
        info["you_born_before_1962"],
        info["you_blind"],
        info["spouse_born_before_1962"],
        info["spouse_blind"],
    )
    line_9 = line_1a
    line_11 = line_9
    taxable = max(0, line_11 - deduction)
    tax = tax_2026(status, taxable)
    payments = line_25a + estimated_dollars
    overpaid = max(0, payments - tax)
    owed = max(0, tax - payments)

    lines = {
        "1a": line_1a,
        "1z": line_1a,
        "9": line_9,
        "10": 0,
        "11a": line_11,
        "11b": line_11,
        "12e": deduction,
        "12f": 0,
        "13a": 0,
        "13b": 0,
        "14": deduction,
        "15": taxable,
        "16": tax,
        "17": 0,
        "18": tax,
        "19": 0,
        "20": 0,
        "21": 0,
        "22": tax,
        "23": 0,
        "24a": tax,
        "24b": 0,
        "24c": tax,
        "25a": line_25a,
        "25b": 0,
        "25c": 0,
        "25d": line_25a,
        "26": estimated_dollars,
        "27a": 0,
        "28": 0,
        "29": 0,
        "30": 0,
        "31": 0,
        "32a": 0,
        "32b": 0,
        "32c": 0,
        "33": payments,
        "34": overpaid,
        "35a": overpaid,
        "36": 0,
        "37": owed,
        "38": 0,
    }

    warnings: List[str] = []
    seen_warnings = set()
    for record in records:
        for warning in record.get("warnings") or []:
            if warning not in seen_warnings:
                warnings.append(warning)
                seen_warnings.add(warning)
    social_security_w2s = sum(
        1 for record in records
        if (record.get("box4") or Decimal("0")) > 0)
    if social_security_w2s > 1:
        warnings.append(
            "More than one W-2 has Social Security tax withheld. Check for an "
            "excess Social Security credit on Schedule 3; this simple return "
            "does not calculate it.")
    if any(record.get("state_boxes") for record in records):
        warnings.append(
            "State tax boxes are present. A state return may be needed; this "
            "tool prepared the federal Form 1040 only.")
    if overpaid > 0 and direct_deposit is None:
        warnings.append(
            "No bank account was given. Line 35a asks for the refund, and the IRS "
            "will mail a paper check. You can add direct deposit next time.")
    if owed > 0:
        warnings.append(
            f"You owe {format_money(owed)}. You can pay at irs.gov/payments or "
            "mail a check or money order with the return.")
    if any(record.get("tax_year") is None for record in records):
        warnings.append("The W-2 did not show its tax year. Check that it is for 2026.")

    info["notes"] = list(seen_warnings)
    form_fields = _build_form_fields(info, lines, records, direct_deposit)
    summary = _build_summary(info, records, lines, overpaid, owed, warnings, direct_deposit)

    return {
        "tax_year": TAX_YEAR,
        "filing_status": status,
        "filing_status_label": STATUS_LABELS[status],
        "taxpayer": _public_taxpayer(info),
        "w2_count": len(records),
        "w2s": [_public_w2(record) for record in records],
        "lines": lines,
        "refund": overpaid,
        "amount_owed": owed,
        "direct_deposit": _public_direct_deposit(direct_deposit),
        "warnings": warnings,
        "summary": summary,
        "form_fields": form_fields,
        "prepared": True,
        "submitted": False,
    }


# ----------------------------------------------------------------------
# Form 1040 PDF fields
# ----------------------------------------------------------------------

def _build_form_fields(info: Dict[str, Any], lines: Dict[str, int],
                       records: List[Dict[str, Any]],
                       direct_deposit: Optional[Dict[str, str]]) -> Dict[int, Dict[str, str]]:
    page1: Dict[str, str] = {}
    page2: Dict[str, str] = {}

    first = info["first_name"]
    if info.get("middle_initial"):
        first = f"{first} {info['middle_initial']}"
    page1[P1 + "f1_14[0]"] = first
    page1[P1 + "f1_15[0]"] = info["last_name"]
    page1[P1 + "f1_16[0]"] = info["ssn"]

    if info["status"] == "married_jointly":
        spouse_first = info["spouse_first_name"]
        if info.get("spouse_middle_initial"):
            spouse_first = f"{spouse_first} {info['spouse_middle_initial']}"
        page1[P1 + "f1_17[0]"] = spouse_first
        page1[P1 + "f1_18[0]"] = info["spouse_last_name"]
        page1[P1 + "f1_19[0]"] = info["spouse_ssn"]

    page1[P1_ADDR + "f1_20[0]"] = info["street"]
    if info.get("apt"):
        page1[P1_ADDR + "f1_21[0]"] = info["apt"]
    page1[P1_ADDR + "f1_22[0]"] = info["city"]
    page1[P1_ADDR + "f1_23[0]"] = info["state"]
    page1[P1_ADDR + "f1_24[0]"] = info["zip"]

    # Main home in the U.S. for more than half the year.
    page1[P1 + "c1_5[0]"] = "/1"
    if info["status"] == "single":
        page1[P1 + "c1_8[0]"] = "/1"
    else:
        page1[P1 + "c1_8[1]"] = "/2"
    page1[P1 + ("c1_10[1]" if not info["digital_asset"] else "c1_10[0]")] = (
        "/1" if info["digital_asset"] else "/2")
    page1[P1 + ("c1_11[0]" if info["us_citizen"] else "c1_11[1]")] = (
        "/1" if info["us_citizen"] else "/2")
    if info["status"] == "married_jointly":
        page1[P1 + ("c1_12[0]" if info["spouse_us_citizen"] else "c1_12[1]")] = (
            "/1" if info["spouse_us_citizen"] else "/2")

    page1[P1 + "f1_47[0]"] = str(lines["1a"])
    page1[P1 + "f1_57[0]"] = str(lines["1z"])
    page1[P1 + "f1_73[0]"] = str(lines["9"])
    page1[P1 + "f1_75[0]"] = str(lines["11a"])

    page2[P2 + "f2_01[0]"] = str(lines["11b"])
    page2[P2 + "f2_02[0]"] = str(lines["12e"])
    if info.get("you_born_before_1962"):
        page2[P2 + "c2_5[0]"] = "/1"
    if info.get("you_blind"):
        page2[P2 + "c2_6[0]"] = "/1"
    if info["status"] == "married_jointly":
        if info.get("spouse_born_before_1962"):
            page2[P2 + "c2_7[0]"] = "/1"
        if info.get("spouse_blind"):
            page2[P2 + "c2_8[0]"] = "/1"
    page2[P2 + "f2_06[0]"] = str(lines["14"])
    page2[P2 + "f2_07[0]"] = str(lines["15"])
    page2[P2 + "f2_09[0]"] = str(lines["16"])
    page2[P2 + "f2_11[0]"] = str(lines["18"])
    page2[P2 + "f2_15[0]"] = str(lines["22"])
    page2[P2 + "f2_17[0]"] = str(lines["24a"])
    page2[P2 + "f2_19[0]"] = str(lines["24c"])
    page2[P2 + "Line25_ReadOrder[0].f2_20[0]"] = str(lines["25a"])
    page2[P2 + "f2_23[0]"] = str(lines["25d"])
    if lines["26"]:
        page2[P2 + "f2_24[0]"] = str(lines["26"])
    page2[P2 + "f2_34[0]"] = str(lines["33"])
    if lines["34"] > 0:
        page2[P2 + "f2_35[0]"] = str(lines["34"])
        page2[P2 + "f2_36[0]"] = str(lines["35a"])
    if lines["37"] > 0:
        page2[P2 + "f2_40[0]"] = str(lines["37"])
    if direct_deposit and lines["34"] > 0:
        page2[P2 + "RoutingNo[0].f2_37[0]"] = direct_deposit["routing_number"]
        page2[P2 + "AccountNo[0].f2_38[0]"] = direct_deposit["account_number"]
        if direct_deposit["account_type"] == "checking":
            page2[P2 + "c2_15[0]"] = "/1"
        else:
            page2[P2 + "c2_15[1]"] = "/2"

    # No third-party designee unless the user names one (not supported here).
    page2[P2 + "c2_16[1]"] = "/2"

    if info.get("occupation"):
        page2[P2 + "f2_45[0]"] = info["occupation"]
    if info.get("spouse_occupation") and info["status"] == "married_jointly":
        page2[P2 + "f2_47[0]"] = info["spouse_occupation"]
    if info.get("phone"):
        page2[P2 + "f2_49[0]"] = info["phone"]
    if info.get("email"):
        page2[P2 + "f2_50[0]"] = info["email"]
    if info.get("ip_pin"):
        page2[P2 + "f2_46[0]"] = info["ip_pin"]
    if info.get("spouse_ip_pin") and info["status"] == "married_jointly":
        page2[P2 + "f2_48[0]"] = info["spouse_ip_pin"]

    return {0: page1, 1: page2}


def fill_form_1040(template_path: Path, page_fields: Dict[int, Dict[str, str]],
                   output_path: Path) -> Path:
    """Fill the official 1040 PDF and write it with private permissions."""
    try:
        from pypdf import PdfReader, PdfWriter
    except Exception as exc:
        raise TaxError(
            "The PDF library pypdf is not installed. Install pypdf==7.4.2, "
            "then try again.") from exc
    template_path = Path(template_path)
    output_path = Path(output_path)
    if not template_path.is_file():
        raise TaxError(f"The Form 1040 template is missing: {template_path}")
    try:
        reader = PdfReader(str(template_path))
        if len(reader.pages) < 2:
            raise TaxError("The Form 1040 template is not complete.")
        writer = PdfWriter(clone_from=reader)
        for page_index, fields in page_fields.items():
            writer.update_page_form_field_values(
                writer.pages[int(page_index)], fields, auto_regenerate=False)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(output_path.parent, 0o700)
        except OSError:
            pass
        fd, temp_name = tempfile.mkstemp(
            prefix=".f1040_", suffix=".pdf", dir=str(output_path.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                writer.write(handle)
            os.chmod(temp_name, 0o600)
            os.replace(temp_name, output_path)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
    except TaxError:
        raise
    except Exception as exc:
        raise TaxError(f"Could not fill the Form 1040 PDF: {exc}") from exc
    return output_path


# ----------------------------------------------------------------------
# Plain-English outputs
# ----------------------------------------------------------------------

def _build_summary(info: Dict[str, Any], records: List[Dict[str, Any]],
                   lines: Dict[str, int], overpaid: int, owed: int,
                   warnings: List[str],
                   direct_deposit: Optional[Dict[str, str]]) -> str:
    out: List[str] = []
    out.append("HoMo Tax - 2026 Federal Form 1040 Summary")
    out.append("STATUS: PREPARED ONLY - NOT FILED WITH THE IRS")
    out.append("")
    name = info["first_name"]
    if info.get("middle_initial"):
        name += " " + info["middle_initial"]
    name += " " + info["last_name"]
    out.append(f"Taxpayer: {name}")
    out.append(f"Social Security number: {_mask_ssn(info['ssn'])}")
    out.append(f"Filing status: {STATUS_LABELS[info['status']]}")
    out.append(f"Address: {info['street']}"
               + (f", Apt {info['apt']}" if info.get("apt") else ""))
    out.append(f"         {info['city']}, {info['state']} {info['zip']}")
    if info["status"] == "married_jointly":
        spouse = info["spouse_first_name"]
        if info.get("spouse_middle_initial"):
            spouse += " " + info["spouse_middle_initial"]
        spouse += " " + info["spouse_last_name"]
        out.append(f"Spouse: {spouse} ({_mask_ssn(info['spouse_ssn'])})")
    out.append("")
    out.append(f"W-2 forms used: {len(records)}")
    for index, record in enumerate(records, 1):
        employer = record.get("employer_name") or "Employer name not read"
        ein = record.get("employer_ein")
        ein_text = f"EIN {ein[:2]}-{ein[2:]}" if ein else "EIN not read"
        ssn = record.get("employee_ssn")
        ssn_text = _mask_ssn(ssn) if ssn else _mask_last4(record.get("employee_ssn_last4"))
        out.append(
            f"  {index}. {employer} ({ein_text}); worker SSN {ssn_text}; "
            f"box 1 wages {format_money(record['box1'])}; "
            f"box 2 federal withheld {format_money(record['box2'])}")
    out.append("")
    out.append("Form 1040 lines (whole dollars):")
    out.append(f"  1a  W-2 wages .......................... {format_money(lines['1a'])}")
    out.append(f"  1z  Total wages ........................ {format_money(lines['1z'])}")
    out.append(f"  9   Total income ....................... {format_money(lines['9'])}")
    out.append(f"  11a Adjusted gross income .............. {format_money(lines['11a'])}")
    out.append(f"  12e Standard deduction ................. {format_money(lines['12e'])}")
    out.append(f"  15  Taxable income ..................... {format_money(lines['15'])}")
    out.append(f"  16  Tax ............................... {format_money(lines['16'])}")
    out.append(f"  24c Total tax .......................... {format_money(lines['24c'])}")
    out.append(f"  25a Federal income tax withheld ........ {format_money(lines['25a'])}")
    out.append(f"  26  Estimated tax payments ............. {format_money(lines['26'])}")
    out.append(f"  33  Total payments .................... {format_money(lines['33'])}")
    if overpaid > 0:
        out.append(f"  34  Overpaid / refund .................. {format_money(overpaid)}")
        out.append(f"  35a Refund requested .................. {format_money(lines['35a'])}")
        if direct_deposit:
            acct = direct_deposit["account_number"]
            out.append(
                f"  Direct deposit: {direct_deposit['account_type'].title()} account "
                f"ending {acct[-4:]} (routing ending {direct_deposit['routing_number'][-4:]})")
        else:
            out.append("  Direct deposit: not set. The IRS will mail a paper check.")
    elif owed > 0:
        out.append(f"  37  Amount you owe ..................... {format_money(owed)}")
    else:
        out.append("  Refund and amount owed: $0")
    out.append("")
    if warnings:
        out.append("Check these items:")
        for warning in warnings:
            out.append(f"  - {warning}")
        out.append("")
    out.append("Next steps:")
    out.append("  1. Open and print both pages of the filled Form 1040 PDF.")
    out.append("  2. Sign and date page 2. Both spouses sign a joint return.")
    out.append("  3. Attach Copy B of each W-2 to the printed return.")
    if owed > 0:
        out.append(
            f"  4. Pay {format_money(owed)}. Pay online at irs.gov/payments, or mail a "
            "check or money order payable to United States Treasury. Write your "
            "SSN, Form 1040, and 2026 on it.")
    else:
        out.append(
            "  4. If you chose direct deposit, the refund goes to that account. "
            "Otherwise the IRS mails a paper check.")
    out.append(
        "  5. Mail the signed return to the IRS address for your state in the 2026 "
        "Form 1040 instructions, or give it to an IRS-authorized e-file provider.")
    out.append("  6. Keep a copy of the return and W-2s for your records.")
    out.append("")
    out.append(
        "This tool prepared the federal Form 1040 only. It does not include a state "
        "return, dependents, credits, other income, or itemized deductions. It did "
        "not send anything to the IRS.")
    out.append("")
    return "\n".join(out)


def _mask_ssn(ssn: Optional[str]) -> str:
    if ssn and len(str(ssn)) >= 4:
        return "XXX-XX-" + str(ssn)[-4:]
    return "not provided"


def _mask_last4(last4: Optional[str]) -> str:
    return "XXX-XX-" + str(last4) if last4 else "not provided"


def _public_taxpayer(info: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "first_name": info["first_name"],
        "middle_initial": info.get("middle_initial", ""),
        "last_name": info["last_name"],
        "ssn": _mask_ssn(info["ssn"]),
        "spouse_first_name": info.get("spouse_first_name", ""),
        "spouse_last_name": info.get("spouse_last_name", ""),
        "spouse_ssn": _mask_ssn(info["spouse_ssn"]) if info.get("spouse_ssn") else "",
        "address": info["street"],
        "apt": info.get("apt", ""),
        "city": info["city"],
        "state": info["state"],
        "zip": info["zip"],
    }


def _public_w2(record: Dict[str, Any]) -> Dict[str, Any]:
    def money_text(value: Any) -> str:
        amount = value if isinstance(value, Decimal) else Decimal("0.00")
        return f"{amount:.2f}"

    return {
        "tax_year": record.get("tax_year"),
        "employer": record.get("employer_name"),
        "employer_ein": record.get("employer_ein"),
        "employee_name": record.get("employee_name"),
        "employee_ssn": (_mask_ssn(record.get("employee_ssn"))
                         if record.get("employee_ssn")
                         else _mask_last4(record.get("employee_ssn_last4"))),
        "box1": money_text(record.get("box1")),
        "box2": money_text(record.get("box2")),
        "box12_codes": list(record.get("box12_codes") or []),
        "source": record.get("source"),
    }


def _public_direct_deposit(direct_deposit: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
    if not direct_deposit:
        return None
    return {
        "account_type": direct_deposit["account_type"],
        "account_number": "ending " + direct_deposit["account_number"][-4:],
        "routing_number": "ending " + direct_deposit["routing_number"][-4:],
    }


def describe_w2s(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [_public_w2(record) for record in records]
