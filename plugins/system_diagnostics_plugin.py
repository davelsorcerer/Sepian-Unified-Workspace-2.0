#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
system_diagnostics_plugin.py — gives Adam a "nervous system" for the host hardware.

Why this exists:
    To allow Adam to monitor system health, detect resource bottlenecks,
    and optimize tool execution based on real-time telemetry.

Commands:
    get_system_stats  -> CPU, RAM, GPU, and Disk usage.
    get_process_list  -> Top N processes by CPU/Memory usage.
    check_plugin_health -> Basic responsiveness and health check.
"""

from __future__ import annotations

import psutil
try:
    import GPUtil
except ImportError:
    GPUtil = None

from typing import Any, Dict, List, Optional

try:
    from sepian_plugin import SepianPlugin
except Exception:
    SepianPlugin = object

PLUGIN_NAME = "SystemDiagnosticsPlugin"

class SystemDiagnosticsPlugin(SepianPlugin):
    def get_description(self) -> str:
        return "Provides real-time system telemetry (CPU, RAM, GPU, Disk, Processes)."

    def get_commands(self) -> List[str]:
        return ["get_system_stats", "get_process_list", "check_plugin_health"]

    def get_default_config(self) -> Dict[str, Any]:
        return {}

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if command == "get_system_stats":
            return self._cmd_get_system_stats(args)
        elif command == "get_process_list":
            return self._cmd_get_process_list(args)
        elif command == "check_plugin_health":
            return self._cmd_check_plugin_health(args)
        else:
            return {"ok": False, "error": f"Unknown command: {command}"}

    def _cmd_get_system_stats(self, args: Dict[str, Any]) -> Dict[str, Any]:
        try:
            # CPU
            cpu_pct = psutil.cpu_percent(interval=0.1)
            cpu_count = psutil.cpu_count()

            # RAM
            mem = psutil.virtual_memory()
            
            # Disk
            disk = psutil.disk_usage('/')

            # GPU
            gpu_stats = []
            if GPUtil:
                gpus = GPUtil.getGPUs()
                for g in gpus:
                    gpu_stats.append({
                        "name": g.name,
                        "load": g.load * 100,
                        "memory_used": g.memoryUsed,
                        "memory_total": g.memoryTotal,
                        "memory_pct": g.memoryUtil * 100,
                        "temperature": g.temperature
                    })
            else:
                gpu_stats = "GPUtil not installed"

            return {
                "ok": True,
                "cpu": {
                    "overall_pct": cpu_pct,
                    "cores": cpu_count
                },
                "memory": {
                    "total_gb": round(mem.total / (1024**3), 2),
                    "used_gb": round(mem.used / (1024**3), 2),
                    "pct": mem.percent
                },
                "disk": {
                    "total_gb": round(disk.total / (1024**3), 2),
                    "free_gb": round(disk.free / (1024**3), 2),
                    "pct": disk.percent
                },
                "gpu": gpu_stats
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _cmd_get_process_list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        try:
            limit = args.get("limit", 5)
            processes = []
            for proc in psutil.process_iter(['pid', 'name', 'cpu_percent', 'memory_percent']):
                try:
                    processes.append(proc.info)
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    pass
            
            # Sort by CPU usage
            sorted_procs = sorted(processes, key=lambda x: x['cpu_percent'] or 0, reverse=True)
            
            return {
                "ok": True,
                "top_processes": sorted_procs[:limit]
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _cmd_check_plugin_health(self, args: Dict[str, Any]) -> Dict[str, Any]:
        # Basic self-check
        return {
            "ok": True,
            "status": "Healthy",
            "plugin": PLUGIN_NAME,
            "message": "SystemDiagnosticsPlugin is responsive and operational."
        }

if __name__ == "__main__":
    p = SystemDiagnosticsPlugin()
    print("Stats:", p.execute("get_system_stats", {}))
    print("Procs:", p.execute("get_process_list", {"limit": 3}))
    print("Health:", p.execute("check_plugin_health", {}))
