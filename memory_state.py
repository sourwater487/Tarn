"""Versioned current views and independent memory lifecycle dimensions."""

import hashlib
import json
from datetime import datetime
from zoneinfo import ZoneInfo
from favorite_tags import has_favorite_memory_tag

VALIDITY = {"current", "superseded", "expired", "uncertain"}
PROGRESS = {"not_applicable", "pending", "ongoing", "ended"}
RETENTION = {"kept", "favorite", "archived"}


def memory_revision(bucket, *, include_state=True):
    meta = bucket.get("metadata", {})
    fields = ["name", "date", "comments"]
    if meta.get("merge_originals"):
        fields.append("merge_originals")
    if include_state:
        fields += ["resolved", "digested", "pinned", "protected", "type", "memory_lifecycle", "tarn_conflicts"]
    payload = {"content": bucket.get("content", ""), **{key: meta.get(key) for key in fields}}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def current_view(bucket):
    """Legacy automatic views are retained on disk but never applied."""
    return {}


def memory_lifecycle(bucket):
    meta = bucket.get("metadata", {})
    state = dict(meta.get("memory_lifecycle") or {})
    validity = state.get("validity", "current")
    progress = state.get("progress", "ended" if meta.get("resolved") else "not_applicable")
    default_retention = "favorite" if has_favorite_memory_tag(meta.get("tags") or []) else "kept"
    retention = state.get("retention", "archived" if meta.get("type") == "archived" or meta.get("resolved") or meta.get("digested") else default_retention)
    deadline = str(state.get("valid_until") or "")
    if deadline and validity == "current":
        try:
            if datetime.now(ZoneInfo("Asia/Shanghai")).date() > datetime.strptime(deadline, "%Y-%m-%d").date():
                validity = "expired"
        except (ValueError, TypeError):
            pass
    return {"validity": validity if validity in VALIDITY else "current",
            "progress": progress if progress in PROGRESS else "not_applicable",
            "retention": retention if retention in RETENTION else "kept",
            "valid_until": deadline}


def lifecycle_label(bucket):
    state = memory_lifecycle(bucket)
    labels = []
    if state["validity"] != "current":
        labels.append({"superseded": "已替代", "expired": "已过期", "uncertain": "待确认"}[state["validity"]])
    if state["progress"] != "not_applicable":
        labels.append({"pending": "待处理", "ongoing": "进行中", "ended": "已结束"}[state["progress"]])
    labels.append({"kept": "保留", "favorite": "收藏", "archived": "归档"}[state["retention"]])
    return " / ".join(labels)


def current_view_text(bucket):
    """Read and recall use the authored body and rings, never auto rewrites."""
    return ""
