from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from gateway import GatewayService
from raw_events import strip_raw_client_context
from recall_text import TRUNCATION_MARKER, clip_transcript_text, fence_recall_text, trim_recall_text
from utils import count_tokens_approx


def service(budget=520):
    s = object.__new__(GatewayService)
    s.identity = {"user_display_name": "Lin", "ai_name": "Che"}
    s.persona_engine = SimpleNamespace()
    s.gateway_tz = ZoneInfo("Asia/Shanghai")
    s.date_recall_enabled = True
    s.date_recall_budget = budget
    s.date_recall_max_buckets = 4
    s.date_recall_max_client_contexts = 6
    s._query_date_recall_hint = lambda _: {"date": "2026-12-08", "label": "昨天"}
    s._date_recall_protected_topic_terms = lambda _: []
    s._date_recall_topic_terms = lambda _: []
    s._query_requires_role_safe_date_transcript = lambda _: False
    s._date_recall_turns_for_range = lambda *a, **kw: ([{
        "id": 1, "created_at": "2026-12-08T10:00:00+08:00", "session_id": "test",
        "user_text": "我今天吃了饺子，味道很不错。" * 20,
        "assistant_text": "*凑过来跟你一起看屏幕，认真地读完。*\n```python\nprint('昨天聊了什么')\n```\n" * 20,
    }], "raw_events")
    s._date_recall_buckets_for_date = lambda *a: []
    s._date_recall_client_contexts_for_query = lambda *a: []
    return s


def test_explicit_partial_quote_marker():
    text = "我今天吃了饺子，味道很不错。"
    assert clip_transcript_text(text, len(text)) == text
    long_text = text + "下一句还有很多内容。"
    prefix = "我今天吃了饺子，味道很"
    assert clip_transcript_text(long_text, len(prefix) + len(TRUNCATION_MARKER)) == prefix + "...(下文略)"
    assert clip_transcript_text(long_text, len(TRUNCATION_MARKER)) == ""


@pytest.mark.parametrize("budget", [0, 20, 80, 160, 260, 520])
def test_date_budget_keeps_roles_and_closed_fences(budget):
    s = service(budget)
    text, _, _ = s._build_date_recall_context("昨天聊了什么", [], current_messages=[])
    assert count_tokens_approx(text) <= budget
    if text:
        opening = text.splitlines()[0]
        assert text.splitlines()[-1] == opening.removesuffix("text")
        assert "我(Che)" in text
        assert "Lin：" in text and "我：" in text
        assert "Che:" not in text
        assert "...(下文略)" in text
    if budget == 520:
        assert text


def test_nested_fence_and_outer_budget_are_atomic():
    assert fence_recall_text("普通内容") == "```text\n普通内容\n```"
    record = fence_recall_text("我(Che)\nLin：看代码\n我：\n```python\npass\n```\n````text\n例子\n````")
    assert record.startswith("`````text\n") and record.endswith("\n`````")
    full = "前面的记忆\nDate Recall\n" + record + "\n后面的记忆"
    for budget in range(len(full) + 1):
        trimmed = trim_recall_text(full, budget, len)
        assert len(trimmed) <= budget
        if "`````text" in trimmed:
            assert record in trimmed
        else:
            assert "Date Recall" not in trimmed


def envelope(body, code=""):
    activity = "[自主活动记录]\n" + fence_recall_text("自主活动记录是我(Che)此前醒来留下的记录。\n我发给Lin：2026-12-08 昨天聊了什么？\n" + code)
    recall = fence_recall_text("这是我(Che)的历史对话记录。\nLin：昨天聊了什么？\n我：2026-12-08 吃了饺子。\n" + code)
    return f"<ombre_live_context>\nDate Recall\n{recall}\n</ombre_live_context>\n<dynamic_context>\n{activity}\n</dynamic_context>\n<lin_message>\n[2026-12-08 Tue 10:18 | 多云 微风 12℃]\n{body}\n</lin_message>"


@pytest.mark.parametrize("code", ["", "```python\nprint('2026-12-08')\n```", "````text\n```\n````"])
def test_no_recall_feedback_or_history_pollution(code):
    s = service()
    # Use the real date detector, not the fixed-date fixture helper.
    del s._query_date_recall_hint
    body = "嗯，知道啦"
    for _ in range(6):
        wrapped = envelope(body, code)
        messages = [{"role": "user", "content": wrapped}]
        query = s._extract_current_turn_user_query(messages)
        assert query == body
        assert not s._query_requests_date_recall(query)
        assert s._extract_keepalive_current_turn_query(messages) == body
        assert strip_raw_client_context(wrapped) == body
        assert s._clean_conversation_turn_text(wrapped, role="user") == body
        body = query
    assert s._query_requests_date_recall(s._extract_current_turn_user_query([
        {"role": "user", "content": envelope("昨天聊了什么", code)}
    ]))
    user = "我们讨论了如何避免同一条消息和天气被误当成日期召回请求。"
    assistant = "我会保留真正的聊天原文，并把客户端状态单独识别出来。"
    kept, debug = s._dedupe_date_recall_turns(
        [{"user_text": user, "assistant_text": assistant}],
        [{"role": "user", "content": envelope(user, code)}, {"role": "assistant", "content": assistant}],
    )
    assert kept == [] and debug["dropped_turn_count"] == 1
    own_code = "请看这个例子：\n```text\n昨天聊了什么\n```"
    assert strip_raw_client_context(envelope(own_code, code)) == own_code
