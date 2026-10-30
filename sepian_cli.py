"""Offline CLI: --reindex and --recall, plus the GUI launcher.
"""

import json
import sys

from sepian_defaults import DEFAULT_CONFIG
from sepian_env import CONFIG_FILE

def _cli_load_config():
    """
    Mirrors SepianApp._load_config so the CLI sees the same config
    """
    try:
        if CONFIG_FILE.exists():
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            for k, v in DEFAULT_CONFIG.items():
                cfg.setdefault(k, v)
            return cfg
    except Exception:
        pass
    return DEFAULT_CONFIG.copy()

def _cli_reindex(section=None, force=False):
    from memory import embed_all, embed_section, resolve_embeddings_path
    cfg = _cli_load_config()
    npz_path = resolve_embeddings_path(cfg)
    if section:
        print(f"[reindex] section={section!r} force={force}")
        print(f"[reindex] npz target: {npz_path}")
        res = embed_section(cfg, section, force=force)
    else:
        print(f"[reindex] full rebuild force={force}")
        print(f"[reindex] npz target: {npz_path}")
        res = embed_all(cfg, force=force)
    print(f"[reindex] result: {res}")
    if not res.get("ok", False):
        sys.stderr.write(f"[reindex] FAILED: {res.get('error')}\n")
        sys.exit(1)
    print("[reindex] done")
    sys.exit(0)

def _cli_recall(query, k=None, threshold=None, raw=False):
    """
    Runs memory.synthesize_step4 against `query` and prints the result.
    Exits 0 on a grounded answer (deterministic, synthesized, or
    no_ground), exits 1 only on the explicit 'fallback' outcome
    (LLM unreachable / unusable) so shell wrappers can detect it.

    `--raw` prints the recall bundle as JSON and skips synthesis.
    """
    from memory import synthesize_step4
    cfg = _cli_load_config()
    res = synthesize_step4(cfg, query, k=k, threshold=threshold)
    if raw:
        bundle = res.get("bundle") or []
        print(json.dumps({
            "query": query,
            "k": res.get("k"),
            "threshold": res.get("threshold"),
            "top_score": res.get("score"),
            "bundle": bundle,
        }, indent=2))
        sys.exit(0)
    print(f"[recall] outcome={res.get('outcome')} "
          f"score={res.get('score')} threshold={res.get('threshold')} "
          f"k={res.get('k')}")
    fallback_reason = res.get("fallback_reason")
    if fallback_reason:
        print(f"[recall] fallback_reason={fallback_reason}")
    print("---")
    print(res.get("answer") or "")
    outcome = res.get("outcome")
    if outcome == "fallback":
        sys.exit(1)
    sys.exit(0)
