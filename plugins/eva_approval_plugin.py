#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
eva_approval_plugin.py - AI-driven approval gatekeeper.

This plugin acts as the authority for approving tool executions.
Instead of a human modal, it routes requests to Eva for a decision.
"""

from sepian_plugin import SepianPlugin
import logging

class EvaApprovalPlugin(SepianPlugin):
    """Plugin that manages approvals via Eva"""

    def __init__(self):
        self.name = "EvaApprovalPlugin"
        self.enabled = True
        self.config = {}
        self.status_callback = None
        self.bus = None

    def set_bus(self, bus):
        """Inject the system message bus and register for approval requests."""
        self.bus = bus
        self.bus.on("request_approval", self._handle_approval_request)
        self.bus.on("audit_result", self._handle_audit_result)

    def get_description(self):
        return "Routes tool approval requests to Eva for AI-driven authorization."

    def get_commands(self):
        return ["check_status", "update_trust_level"]

    def execute(self, command, args):
        if command == "check_status":
            return {"ok": True, "result": "Eva Approval System is Active"}
        return {"ok": False, "error": f"Unknown command: {command}"}

    def _handle_approval_request(self, payload):
        """Handler for the 'request_approval' event from the bus."""
        print(f"[EvaApproval] Bus event received: Auditing request for {payload.get('path')}")
        if self.bus:
            # Instead of showing the modal immediately, we ask the AI (Eva) to audit it first
            self.bus.emit("request_ai_audit", payload)

    def _handle_audit_result(self, result):
        """Handler for the 'audit_result' event from the AI brain."""
        edit_id = result.get('edit_id')
        verdict = result.get('verdict')
        response = result.get('response', '')

        print(f"[EvaApproval] AI Verdict for {edit_id}: {verdict}")

        if not self.bus:
            return

        if verdict == 'approve':
            print(f"[EvaApproval] Auto-approving {edit_id} based on AI audit.")
            self.bus.emit("execute_approval", {"edit_id": edit_id, "approved": True})
        elif verdict == 'reject':
            print(f"[EvaApproval] Auto-rejecting {edit_id} based on AI audit: {response}")
            self.bus.emit("execute_approval", {"edit_id": edit_id, "approved": False})
        else:
            print(f"[EvaApproval] AI unsure or critical change. Triggering manual modal for {edit_id}.")
            self.bus.emit("show_approval_modal", {"edit_id": edit_id})

    def request_approval(self, payload):
        """
        The core method called by other plugins.
        payload: { 'cmd': ..., 'reason': ..., 'plugin': ... }
        """
        cmd = payload.get('cmd', 'Unknown Command')
        reason = payload.get('reason', 'No reason provided')
        plugin_name = payload.get('plugin', 'Unknown Plugin')

        # This is where the magic happens.
        # We will route this to the main app to prompt Eva.
        # For now, we return a request that the main app can intercept.
        
        print(f"[EvaApproval] Requesting permission for {plugin_name}: {cmd} ({reason})")
        
        # We return a special signal that the main app knows means 'Ask Eva'
        return {"ok": True, "decision": "ask_eva", "payload": payload}

if __name__ == "__main__":
    p = EvaApprovalPlugin()
    print(f"Loaded {p.name}")