"""Presentation-only clipping for recalled text; stored memory remains untouched."""
import re


def clip_recall_text(text: str, max_chars: int, *, word_fallback: bool = True) -> str:
    text = str(text or "").strip()
    if len(text) <= max_chars:
        return text
    if max_chars <= 1:
        return ""
    prefix = text[:max_chars - 1]
    # Prefer complete sentences; use a later clause when the only sentence is tiny.
    strong = list(re.finditer(r'[。！？!?](?:[”’」』）)\]】]*)|\.(?=\s|$)', prefix))
    clauses = list(re.finditer(r'[，,；;](?:[”’」』）)\]】]*)', prefix))
    end = strong[-1].end() if strong else 0
    if clauses and end < len(prefix) * 0.5:
        end = max(end, clauses[-1].end())
    if not end and word_fallback:
        # Never leave half an English word; uninterrupted text is omitted.
        spaces = list(re.finditer(r'\s+', prefix))
        end = spaces[-1].start() if spaces else 0
    return prefix[:end].rstrip() + "…" if end else ""


def unique_matched_moment(body: str, matched: str) -> str:
    def key(value):
        return re.sub(r'\s+', '', str(value or '')).rstrip('.…')
    needle = key(matched)
    return "" if not needle or needle in key(body) else matched


def trim_recall_text(text: str, budget: int, count_tokens) -> str:
    if budget <= 0:
        return ""
    if count_tokens(text) <= budget:
        return text
    kept = []
    for line in text.splitlines():
        candidate = "\n".join([*kept, line])
        if count_tokens(candidate) <= budget:
            kept.append(line)
            continue
        low, high = 0, len(line)
        while low < high:
            mid = (low + high + 1) // 2
            if count_tokens("\n".join([*kept, line[:mid] + "…"])) <= budget:
                low = mid
            else:
                high = mid - 1
        clipped = clip_recall_text(line, low, word_fallback=False)
        if clipped and count_tokens("\n".join([*kept, clipped])) <= budget:
            kept.append(clipped)
        break
    # Do not leave a dangling field label with its payload removed.
    while kept and (not kept[-1].strip() or kept[-1].rstrip().endswith(":") or
                    re.search(r'\b(?:bucket_window|bucket_capsule|bucket_brief|bucket_original)$', kept[-1])):
        kept.pop()
    return "\n".join(kept).rstrip()
