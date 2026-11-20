import ast
import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bucket_manager import BucketManager
from memory_reconciliation import MemoryReconciler, POLICY_PATH, validate_proposal, sources_for
from memory_state import current_view, current_view_text, memory_lifecycle, memory_revision
from memory_moments import parse_bucket_moments
from memory_preview import recent_ring_preview
from utils import bucket_content_for_recall


class ReconciliationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.manager = BucketManager({'buckets_dir': self.temp.name})
        self.engine = MemoryReconciler(self.manager, lambda: None)
        self.engine.propose = AsyncMock(side_effect=AssertionError('automatic model call'))

    async def test_new_and_duplicate_writes_preserve_authored_text_without_model(self):
        text = '我没讲道理，先抱着ta。\n\n### reflection\n我很珍惜ta愿意开口。'
        first, _, merged = await self.engine.write(text, name='原记忆')
        second, _, merged2 = await self.engine.write(text, name='第二条')
        self.assertFalse(merged or merged2)
        self.assertNotEqual(first, second)
        for bid in (first, second):
            bucket = await self.manager.get(bid)
            self.assertEqual(bucket['content'], text)
            self.assertNotIn('tarn_view', bucket['metadata'])
        self.engine.propose.assert_not_called()

    async def test_progress_is_not_automatically_merged(self):
        old, _, _ = await self.engine.write('我考虑黑猫。')
        before = await self.manager.get(old)
        new, _, merged = await self.engine.write('我后来改选黑龙。')
        self.assertFalse(merged)
        self.assertNotEqual(old, new)
        self.assertEqual(before, await self.manager.get(old))

    async def test_edit_and_ring_never_trigger_rewrite(self):
        bid, _, _ = await self.engine.write('我陪着ta。')
        await self.manager.add_comment(bid, '我后来去找ta了。')
        before = await self.manager.get(bid)
        self.assertFalse(await self.engine.refresh(bid))
        self.assertEqual(before, await self.manager.get(bid))
        self.engine.propose.assert_not_called()

    def legacy_bucket(self, stale=False):
        bucket = {'id': 'legacy', 'content': '我没讲道理，先抱着ta。', 'metadata': {
            'name': '旧记忆', 'type': 'dynamic', 'comments': [{'id': 'ring', 'content': '我后来认真夸了ta。'}]}}
        bucket['metadata']['tarn_view'] = {'source_revision': 'stale' if stale else memory_revision(bucket, include_state=False),
            'facts': [{'text': '对方机械地回应用户。', 'evidence': []}],
            'state': {'validity': 'expired', 'progress': 'ended'}}
        return bucket

    def test_all_legacy_views_are_inert_and_sources_remain_intact(self):
        for stale in (False, True):
            bucket = self.legacy_bucket(stale)
            before = copy.deepcopy(bucket)
            self.assertEqual(current_view(bucket), {})
            self.assertEqual(current_view_text(bucket), '')
            text = bucket_content_for_recall(bucket)
            self.assertIn('我没讲道理', text)
            self.assertNotIn('机械', text)
            preview = recent_ring_preview(bucket, text)
            self.assertIn('我后来认真夸了ta', preview)
            self.assertNotIn('机械', preview)
            moments = '\n'.join(m['text'] for m in parse_bucket_moments(bucket))
            self.assertIn('我没讲道理', moments)
            self.assertIn('我后来认真夸了ta', moments)
            self.assertNotIn('机械', moments)
            self.assertEqual(before, bucket)

    def test_manual_labels_do_not_change_body_or_apply_generated_state(self):
        bucket = self.legacy_bucket()
        self.assertEqual(memory_lifecycle(bucket)['validity'], 'current')
        self.assertEqual(memory_lifecycle(bucket)['progress'], 'not_applicable')
        bucket['metadata']['memory_lifecycle'] = {'validity': 'uncertain', 'progress': 'pending'}
        self.assertEqual(memory_lifecycle(bucket)['validity'], 'uncertain')
        self.assertEqual(memory_lifecycle(bucket)['progress'], 'pending')
        self.assertEqual(bucket['content'], '我没讲道理，先抱着ta。')

    def test_draft_validation_rejects_narrator_and_name_rewrites(self):
        bucket = self.legacy_bucket()
        sources = sources_for(bucket)
        ref = {'source_id': sources[0]['source_id'], 'quote': sources[0]['text']}
        for text in ('对方先抱着Lin。', '用户先抱着ta。', 'Che先抱着ta。', '我先抱着用户。'):
            value = {'relation': 'new', 'target_id': '', 'facts': [{'text': text, 'evidence': [ref]}],
                     'reflections': [], 'state': {'validity': 'current', 'progress': 'not_applicable'}}
            with self.assertRaisesRegex(ValueError, 'first-person'):
                validate_proposal(value, sources, set(), bucket['id'])
        value['facts'][0]['text'] = sources[0]['text']
        self.assertEqual(validate_proposal(value, sources, set(), bucket['id'])['facts'][0]['text'], bucket['content'])

    async def test_retired_endpoint_requires_auth_and_cannot_restore_views(self):
        from starlette.responses import JSONResponse
        tree = ast.parse(Path('server.py').read_text())
        node = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'api_bucket_reconciliation')
        node.decorator_list = []
        ns = {'_require_dashboard_auth': lambda r: JSONResponse({}, status_code=401)}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'route', 'exec'), ns)
        request = SimpleNamespace(json=AsyncMock(return_value={'restore_view_id': 'old'}))
        self.assertEqual((await ns['api_bucket_reconciliation'](request)).status_code, 401)
        ns['_require_dashboard_auth'] = lambda r: None
        self.assertEqual((await ns['api_bucket_reconciliation'](request)).status_code, 410)
        request.json.assert_not_called()

    def test_deployed_prompt_matches_approved_rules(self):
        document = Path('docs/write-policy-proposal.md').read_text()
        rules = document.split('## 固定规则\n\n', 1)[1].split('\n## 工程实现', 1)[0].strip()
        self.assertEqual(POLICY_PATH.read_text().strip(), rules)


if __name__ == '__main__':
    unittest.main()
