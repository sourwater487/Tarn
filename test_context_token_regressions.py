import ast
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo
import pytest
from gateway import GatewayService
from raw_events import strip_raw_client_context, extract_raw_client_context


def service():
    s = object.__new__(GatewayService)
    s.persona_engine = SimpleNamespace()
    s.identity = {'user_display_name': 'Lin', 'ai_name': 'Che'}
    s.gateway_tz = ZoneInfo('Asia/Shanghai')
    return s


@pytest.mark.parametrize('weekday', ['', ' Mon', ' Tue', ' Wed', ' Thu', ' Fri', ' Sat', ' Sun'])
def test_weekday_status_is_observation_not_date_query(weekday):
    s = service()
    raw = f'<lin_message>\n[2026-12-08{weekday} 10:18 | 多云 微风 12℃]\n嗯，知道啦\n</lin_message>'
    q = s._extract_current_turn_user_query([{'role': 'user', 'content': raw}])
    assert q == '嗯，知道啦'
    assert not s._query_requests_date_recall(q)
    assert s._extract_keepalive_current_turn_query([{'role': 'user', 'content': raw}]) == q
    assert extract_raw_client_context(raw)['observed_at'] == '2026-12-08 10:18'
    assert extract_raw_client_context(raw)['weather'] == '多云 微风 12℃'
    assert s._query_requests_date_recall('昨天聊了什么')
    assert s._query_requests_date_recall('昨天天气怎么样')


def test_weekday_history_still_dedupes_date_transcripts():
    s = service()
    user = '我们讨论了如何避免同一条消息和天气被误当成日期召回请求。'
    assistant = '我会保留真正的聊天原文，并把客户端状态单独识别出来。'
    turns = [{'user_text': user, 'assistant_text': assistant}]
    messages = [{'role': 'user', 'content': f'<lin_message>[2026-12-08 Tue 10:18 | 多云 微风 12℃]\n{user}</lin_message>'}, {'role': 'assistant', 'content': assistant}]
    kept, debug = s._dedupe_date_recall_turns(turns, messages)
    assert kept == []
    assert debug['dropped_turn_count'] == 1


def test_reminder_generated_title_only_appears_once():
    s = service()
    s.active_reminders_enabled = True
    s.active_reminder_inject_limit = 5
    s.state_store = SimpleNamespace(get_current_round=lambda _: 1)
    s.reminder_store = SimpleNamespace(due=lambda **_: [
        {'id': 'one', 'title': '记得带伞', 'content': '记得带伞'},
        {'id': 'two', 'title': '睡前', 'content': '睡前把闹钟确认一下'},
        {'id': 'three', 'title': '不同标题', 'content': '独立正文'},
    ])
    text, ids = s._build_active_reminders_block('test')
    assert text.count('记得带伞') == 1
    assert text.count('睡前') == 1
    assert '不同标题: 独立正文' in text
    assert ids == ['one', 'two', 'three']


@pytest.mark.asyncio
async def test_comment_ack_does_not_echo_memory_or_comments():
    # Exercise the actual tool body without initializing the production MCP server.
    node = next(n for n in ast.parse(Path('server.py').read_text()).body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'comment_bucket')
    node.decorator_list = []
    saved = {}
    class Buckets:
        async def get(self, _): return {'metadata': {'comments': ['large historical comment']}, 'content': 'large memory'}
        async def add_comment(self, bucket_id, content, **kwargs):
            saved.update(id=bucket_id, content=content, **kwargs)
            return {'id': 'new-ring', 'content': content}
    import re
    scope = dict(_coerce_memory_id=str, MEMORY_ID_RE=re.compile(r'[a-z0-9]+'), strip_raw_client_context=strip_raw_client_context,
                 bucket_mgr=Buckets(), _ai_author_name=lambda: 'Che', _queue_memory_reconciliation=lambda _: None,
                 _queue_embedding_refresh=lambda _: True)
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'server.py', 'exec'), scope)
    result = await scope['comment_bucket']('abc123', '模型写下的原文')
    assert result == {'status': 'commented', 'id': 'abc123', 'comment_id': 'new-ring'}
    assert saved['content'] == '模型写下的原文'
    assert await scope['comment_bucket']('abc123', '') == {'error': 'empty content'}
