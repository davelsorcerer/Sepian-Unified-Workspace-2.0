#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tax_plugin.py - prepare a 2026 federal Form 1040 from W-2s in the chat.

Commands:
    list_w2s         read the W-2s and show the boxes Adam found
    prepare_return   build the return, fill the official Form 1040 PDF,
                     and write a plain-English filing summary

This plugin prepares a paper-ready return.  It never sends anything to the
IRS and it never sends tax data over the network.  Files are saved under
~/Documents/HoMo Tax/2026/ with owner-only permissions and are returned with
a link for the owner's Files page.

The web layer puts this plugin behind the owner's password (lock_power_plugins
in sepian_web.py), and execute() also refuses a public visitor's turn.
"""

from __future__ import annotations

import os
import re
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

try:
    import sepian_tax
except Exception:  # pragma: no cover - standalone fallback for tests
    from .. import sepian_tax  # type: ignore

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover
    SepianPlugin = object

_ATTACHED_RE = re.compile(
    r"\[Attached file: (?P<name>[^\n]+?) \u2014 (?P<size>\d+) bytes[^\n]*\]\n"
    r"<<<begin>>>\n(?P<text>.*?)\n<<<end>>>",
    re.S,
)

DEFAULT_OUTPUT_DIR = "~/Documents/HoMo Tax"


class TaxPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Adam's federal tax-preparation tool (2026 Form 1040, W-2 only)."""

    def __init__(self) -> None:
        super().__init__()
        self.name = "TaxPlugin"
        self.app = None
        self.web_gate = None
        self.config = self.get_default_config()

    # ------------------------------------------------------------------
    # SepianPlugin contract
    # ------------------------------------------------------------------
    def get_description(self) -> str:
        return (
            "Prepares a 2026 federal Form 1040 PDF from W-2s attached to the "
            "chat. Supports simple single or married-filing-jointly returns "
            "with W-2 income and the standard deduction only. Saves a "
            "ready-to-sign PDF and summary on this computer; never submits "
            "anything to the IRS."
        )

    def get_commands(self) -> List[str]:
        return ["list_w2s", "prepare_return"]

    def get_default_config(self) -> Dict[str, Any]:
        return {"output_dir": DEFAULT_OUTPUT_DIR}

    def set_app(self, app) -> None:
        self.app = app

    # ------------------------------------------------------------------
    # Owner gate
    # ------------------------------------------------------------------
    def _owner_gate(self) -> Optional[Dict[str, Any]]:
        gate = getattr(self, "web_gate", None)
        if gate is not None:
            try:
                allowed = bool(gate())
            except Exception:
                allowed = False
            if not allowed:
                return {
                    "ok": False,
                    "needs_password": True,
                    "error": ("locked: the tax tools need the owner password. "
                              "Unlock the page, then ask again."),
                }
        app = self.app
        if app is not None and bool(getattr(app, "_turn_public", False)):
            return {
                "ok": False,
                "error": "The tax tools are private and only work for the owner.",
            }
        return None

    # ------------------------------------------------------------------
    # Chat attachments
    # ------------------------------------------------------------------
    @staticmethod
    def attachment_blocks(content: Any) -> List[Tuple[str, str]]:
        """Extract (name, text) pairs from a user message's inline blocks."""
        if not isinstance(content, str):
            return []
        return [(match.group("name").strip(), match.group("text"))
                for match in _ATTACHED_RE.finditer(content)]

    def _chat_w2_attachments(self) -> List[Tuple[str, str]]:
        """W-2 attachments from the newest run of upload messages.

        If the user uploads one W-2 in each of two messages and then asks to
        file, both messages are collected.  Older uploads separated by a
        message without W-2s are left alone, so last year's W-2 is not
        mixed into this return by mistake.
        """
        app = self.app
        messages = getattr(app, "messages", None) if app is not None else None
        if not isinstance(messages, list):
            return []
        started = False
        found: List[Tuple[str, str]] = []
        for message in reversed(messages):
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            blocks = self.attachment_blocks(message.get("content"))
            if not blocks:
                continue
            w2_blocks = [(name, text) for name, text in blocks
                         if sepian_tax.is_w2_text(text)]
            if w2_blocks:
                started = True
                found.extend(w2_blocks)
            elif started:
                break
        found.reverse()  # keep the order the user attached them
        return found

    def _attachments(self, args: Dict[str, Any]) -> List[Tuple[str, str]]:
        if args.get("attachments") and not self._chat_w2_attachments():
            supplied = args.get("attachments")
            if isinstance(supplied, str):
                supplied = [supplied]
            return [(f"attachment {i}", str(text))
                    for i, text in enumerate(supplied or [], 1)]
        return self._chat_w2_attachments()

    # ------------------------------------------------------------------
    # Output files
    # ------------------------------------------------------------------
    def _output_dir(self) -> Path:
        raw = str(self.config.get("output_dir") or DEFAULT_OUTPUT_DIR).strip()
        base = Path(os.path.expanduser(raw or DEFAULT_OUTPUT_DIR))
        return base / str(sepian_tax.TAX_YEAR)

    @staticmethod
    def _safe_name(value: Any) -> str:
        text = re.sub(r"[^A-Za-z0-9]+", "_", str(value or "")).strip("_")
        return text[:40] or "Taxpayer"

    @staticmethod
    def _write_private(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        fd, temp_name = tempfile.mkstemp(
            prefix=".tax_", suffix=".txt", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.chmod(temp_name, 0o600)
            os.replace(temp_name, path)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise

    @staticmethod
    def _download_url(path: Path) -> str:
        return "/api/files/raw?path=" + quote(str(path), safe="") + "&download=1"

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------
    def _cmd_list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        attachments = self._attachments(args)
        try:
            records, notes = sepian_tax.collect_w2s(args, attachments)
        except sepian_tax.TaxError as exc:
            return {"ok": False, "error": str(exc)}
        total_box1 = sum((r["box1"] for r in records), Decimal("0.00"))
        total_box2 = sum((r["box2"] for r in records), Decimal("0.00"))
        warnings: List[str] = []
        for record in records:
            for warning in record.get("warnings") or []:
                if warning not in warnings:
                    warnings.append(warning)
        return {
            "ok": True,
            "count": len(records),
            "w2s": sepian_tax.describe_w2s(records),
            "total_box1": f"{total_box1:.2f}",
            "total_box2": f"{total_box2:.2f}",
            "warnings": warnings,
            "notes": notes,
        }

    def _cmd_prepare(self, args: Dict[str, Any]) -> Dict[str, Any]:
        attachments = self._attachments(args)
        try:
            records, notes = sepian_tax.collect_w2s(args, attachments)
        except sepian_tax.TaxError as exc:
            return {"ok": False, "error": str(exc)}
        try:
            result = sepian_tax.build_return(args, records)
        except sepian_tax.MissingInfo as exc:
            return {
                "ok": False,
                "error": str(exc),
                "missing_fields": exc.fields,
                "w2_count": len(records),
                "w2s": sepian_tax.describe_w2s(records),
                "notes": notes,
                "message": ("Ask the user for the missing details. Do not invent "
                            "them, and do not prepare the return until they answer."),
            }
        except sepian_tax.TaxError as exc:
            return {"ok": False, "error": str(exc), "w2_count": len(records)}

        output_dir = self._output_dir()
        last = self._safe_name(result["taxpayer"]["last_name"])
        base = f"Form_1040_{sepian_tax.TAX_YEAR}_{last}"
        pdf_path = output_dir / f"{base}.pdf"
        summary_path = output_dir / f"{base}_summary.txt"
        try:
            sepian_tax.fill_form_1040(
                sepian_tax.FORM_TEMPLATE, result.pop("form_fields"), pdf_path)
            self._write_private(summary_path, result["summary"])
        except (sepian_tax.TaxError, OSError) as exc:
            return {"ok": False, "error": str(exc), "w2_count": len(records)}

        out = dict(result)
        out.update({
            "ok": True,
            "pdf_path": str(pdf_path),
            "summary_path": str(summary_path),
            "download_url": self._download_url(pdf_path),
            "summary_download_url": self._download_url(summary_path),
            "notes": notes,
            "submitted": False,
            "message": (
                "Prepared Form 1040 and the filing summary. Nothing was sent to "
                "the IRS. Print, sign, attach the W-2 copies, and mail the return "
                "or give it to an IRS-authorized e-file provider."
            ),
        })
        try:
            self.notify_status("Prepared Form 1040 for 2026")
        except Exception:
            pass
        return out

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------
    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        gate = self._owner_gate()
        if gate is not None:
            return gate
        args = args if isinstance(args, dict) else {}
        cmd = str(command or "").strip().lower()
        try:
            if cmd in ("list_w2s", "read_w2s", "show_w2s"):
                return self._cmd_list(args)
            if cmd in ("prepare_return", "prepare", "file_return",
                       "prepare_taxes", "file"):
                return self._cmd_prepare(args)
        except sepian_tax.TaxError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": f"Tax tool error: {exc}"}
        return {
            "ok": False,
            "error": f"Unknown tax command: {command}",
            "available": self.get_commands(),
        }


def get_plugin() -> TaxPlugin:
    return TaxPlugin()
