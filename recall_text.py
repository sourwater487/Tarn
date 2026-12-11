"""Presentation-only clipping for recalled text; stored memory remains untouched."""
import re

TRUNCATION_MARKER = "...(下文略)"


def fence_recall_text(text: str) -> str:
    runs = re.findall(r"`{3,}", text)
    fence = "`" * max(3, max((len(run) + 1 for run in runs), default=3))
    return f"{fence}text\n{text}\n{fence}"


def clip_transcript_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= len(TRUNCATION_MARKER):
        return ""
    return text[:max_chars - len(TRUNCATION_MARKER)].rstrip() + TRUNCATION_MARKER


def clip_recall_text(text: str, max_chars: int, *, word_fallback: bool = True) -> str:
    text = str(text or "").strip()
    if len(text) <= max_chars:
        return text
    if max_chars <= len(TRUNCATION_MARKER):
        return ""
    prefix = text[:max_chars - len(TRUNCATION_MARKER)]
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
    return prefix[:end].rstrip() + TRUNCATION_MARKER if end else ""


def unique_matched_moment(body: str, matched: str) -> str:
    def key(value):
        return re.sub(r'\s+', '', str(value or '').removesuffix(TRUNCATION_MARKER)).rstrip('.…')
    needle = key(matched)
    return "" if not needle or needle in key(body) else matched


def trim_recall_text(text: str, budget: int, count_tokens) -> str:
    if budget <= 0:
        return ""
    if count_tokens(text) <= budget:
        return text
    kept = []
    lines = iter(text.splitlines())
    for line in lines:
        opening = re.fullmatch(r"(`{3,})text", line)
        if opening:
            # A rendered historical record is atomic at the outer budget layer.
            # Never expose half a speaker label or an unclosed code fence.
            block = [line]
            for inner in lines:
                block.append(inner)
                if inner == opening.group(1):
                    break
            if block[-1] != opening.group(1):
                break
            candidate = "\n".join([*kept, *block])
            if count_tokens(candidate) > budget:
                if kept and kept[-1] == "Date Recall":
                    kept.pop()
                break
            kept.extend(block)
            continue
        candidate = "\n".join([*kept, line])
        if count_tokens(candidate) <= budget:
            kept.append(line)
            continue
        low, high = 0, len(line)
        while low < high:
            mid = (low + high + 1) // 2
            if count_tokens("\n".join([*kept, line[:mid] + TRUNCATION_MARKER])) <= budget:
                low = mid
            else:
                high = mid - 1
        clipped = clip_recall_text(line, low + len(TRUNCATION_MARKER), word_fallback=False)
        if clipped and count_tokens("\n".join([*kept, clipped])) <= budget:
            kept.append(clipped)
        break
    # Do not leave a dangling field label with its payload removed.
    while kept and (not kept[-1].strip() or kept[-1].rstrip().endswith(":") or
                    re.search(r'\b(?:bucket_window|bucket_capsule|bucket_brief|bucket_original)$', kept[-1])):
        kept.pop()
    return "\n".join(kept).rstrip()
