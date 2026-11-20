import ast
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock
from types import SimpleNamespace

from bucket_manager import BucketManager
from memory_review import MemoryReview
from memory_state import current_view
from memory_layers import can_bucket_be_recent_context


class ReviewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.manager = BucketManager({'buckets_dir': self.temp.name + '/buckets'})
        self.generator = SimpleNamespace(propose=AsyncMock(return_value={'facts': [{'text': '最终确定黑龙。'}], 'reflections': []}))
        self.review = MemoryReview(self.manager, self.temp.name + '/state', reconciler=self.generator)
        self.a = await self.manager.create(content='旧决定：黑猫', name='玩偶', created='2026-01-01T00:00:00+00:00')
        self.b = await self.manager.create(content='后来确定黑龙', name='后续决定', created='2026-02-01T00:00:00+00:00')

    async def proposal(self):
        proposal = await self.review.submit(self.a, self.b, '同一玩偶的后续记录')
        await self.review.detail(proposal['id'])
        return self.review.load()['proposals'][proposal['id']]

    async def test_trace_merge_uses_actual_module_json_import(self):
        import json
        tree = ast.parse(Path('server.py').read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'trace')
        fn.decorator_list = []
        imports = [n for n in tree.body if isinstance(n, ast.Import) and any(a.name == 'json' for a in n.names)]
        namespace = {'memory_review': self.review, '_coerce_memory_id': lambda value: value}
        exec(compile(ast.Module(body=[*imports, fn], type_ignores=[]), 'trace-test', 'exec'), namespace)
        result = json.loads(await namespace['trace'](self.a, merge_with=self.b, merge_reason='重复'))
        self.assertEqual(result['status'], 'pending')
        self.assertIn(result['merge_proposal_id'], self.review.load()['proposals'])

    async def test_resubmit_changed_source_replaces_old_pending_proposal(self):
        old = await self.proposal()
        await self.manager.add_comment(self.b, '新年轮')
        self.assertTrue((await self.review.detail(old['id']))['stale'])
        fresh = await self.proposal()
        self.assertNotEqual(old['id'], fresh['id'])
        self.assertEqual(self.review.load()['proposals'][old['id']]['replacement_id'], fresh['id'])
        self.assertEqual(self.review.load()['proposals'][old['id']]['status'], 'invalidated')
        self.assertFalse((await self.review.detail(fresh['id']))['stale'])
        await self.review.decide(fresh['id'], 'approve')

    async def test_draft_edit_approval_and_model_read_do_not_repeat_old_bodies(self):
        import re
        from memory_state import memory_lifecycle, lifecycle_label, current_view_text
        from utils import bucket_content_for_recall
        await self.manager.add_comment(self.a, '我记得当时很开心', kind='feel')
        await self.manager.add_comment(self.b, '我会记住这个决定', kind='feel')
        p = await self.proposal()
        before = await self.manager.list_all()
        draft = '最终正文：确认选择黑龙，还没有购买。'
        edited = await self.review.decide(p['id'], 'edit', content=draft, expected_draft_version=1)
        self.assertEqual(before, await self.manager.list_all())
        self.assertEqual((await self.review.detail(p['id']))['preview']['content'], draft)
        self.assertEqual(self.generator.propose.await_count, 1)
        with self.assertRaises(ValueError):
            await self.review.decide(p['id'], 'approve', content='另一处旧草稿', expected_draft_version=1)
        await self.review.decide(p['id'], 'approve', content=draft, expected_draft_version=edited['draft_version'])
        bucket = await self.manager.get(self.a)
        self.assertEqual(bucket_content_for_recall(bucket), draft)
        from memory_preview import recent_ring_preview
        preview = recent_ring_preview(bucket, bucket_content_for_recall(bucket))
        self.assertIn(draft, preview)
        self.assertIn('我会记住这个决定', preview)
        self.assertNotIn('旧决定：黑猫', preview)
        tree = ast.parse(Path('server.py').read_text())
        nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in {'_bucket_read_payload', 'read_bucket'}]
        for n in nodes: n.decorator_list = []
        namespace = {'normalize_memory_metadata': lambda b: {}, 'strip_wikilinks': lambda t: t,
                     'current_view': current_view, 'current_view_text': current_view_text,
                     'memory_lifecycle': memory_lifecycle, 'lifecycle_label': lifecycle_label,
                     'decay_engine': SimpleNamespace(calculate_score=lambda m: 0),
                     'bucket_mgr': self.manager, '_coerce_memory_id': lambda v: v,
                     'MEMORY_ID_RE': re.compile(r'^[A-Za-z0-9_.:-]+$')}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'payload-test', 'exec'), namespace)
        result = await namespace['read_bucket'](self.a)
        self.assertEqual(result['content'], draft)
        self.assertEqual(set(result), {'id', 'name', 'date', 'content', 'comments', 'lifecycle'})
        self.assertEqual(set(result['lifecycle']), {'validity', 'progress', 'retention'})
        self.assertTrue(all(set(r) == {'comment_id', 'kind', 'date', 'content'} for r in result['comments']))
        detailed = await namespace['read_bucket'](self.a, verbose=True)
        self.assertIn('metadata', detailed)
        self.assertIn('score', detailed)
        for key in ('current_view', 'current_text', 'view_revisions'):
            self.assertNotIn(key, detailed)
        self.assertEqual(detailed['content'], result['content'])
        self.assertEqual([r['id'] for r in detailed['metadata']['comments']], [r['comment_id'] for r in result['comments']])
        self.assertEqual(len(result['comments']), 2)
        self.assertNotIn('旧决定：黑猫', str(result))
        self.assertNotIn('后来确定黑龙', str(result))
        history = await namespace['read_bucket'](self.a, include_history=True)
        self.assertEqual(len(history['history']), 2)
        redirected = await namespace['read_bucket'](self.b)
        self.assertEqual(redirected['content'], draft)
        self.assertEqual(redirected['id'], self.a)

    async def test_failed_generation_allows_manual_draft_but_not_empty_approval(self):
        self.generator.propose.return_value = None
        p = await self.proposal()
        self.assertIn('draft_error', p)
        self.assertIsNone((await self.review.detail(p['id']))['preview'])
        with self.assertRaises(ValueError):
            await self.review.decide(p['id'], 'approve')
        with self.assertRaises(ValueError):
            await self.review.decide(p['id'], 'edit', content='  ')
        await self.review.decide(p['id'], 'edit', content='手工整理的正文', expected_draft_version=0)
        await self.review.decide(p['id'], 'approve', expected_draft_version=1)
        self.assertEqual((await self.manager.get(self.a))['content'], '手工整理的正文')

    async def test_draft_uses_existing_reconciler_and_grounded_model_output(self):
        import json
        from memory_reconciliation import MemoryReconciler
        value = {'relation': 'progress', 'target_id': self.a, 'reason': '更新选择',
                 'facts': [{'text': '最终选择黑龙。', 'evidence': [{'source_id': self.b + ':body', 'quote': '后来确定黑龙'}]}],
                 'reflections': [{'text':'模型改写的反思，不应覆盖原话'}], 'state': {'validity': 'current', 'progress': 'not_applicable'}}
        create = AsyncMock(return_value=SimpleNamespace(choices=[SimpleNamespace(finish_reason='stop', message=SimpleNamespace(content=json.dumps(value)))]))
        generator = SimpleNamespace(client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
                                    model='fixture', _completion_options=lambda **kwargs: kwargs)
        await self.manager.update(self.a, content='旧决定：黑猫\n\n### reflection\n我记得这次挑选。')
        self.review.reconciler = MemoryReconciler(self.manager, lambda: generator)
        p = await self.proposal()
        self.assertEqual(p['draft_content'], '最终选择黑龙。\n\n我记得这次挑选。')
        self.assertNotIn('模型改写', p['draft_content'])
        self.assertEqual(create.await_count, 1)
        material = json.loads(create.call_args.kwargs['messages'][1]['content'])
        self.assertEqual(material['fixed_target_id'], self.a)
        self.assertEqual({source['bucket_id'] for source in material['sources']}, {self.a, self.b})

    async def test_generation_discards_result_if_source_changes(self):
        async def changed(*args, **kwargs):
            await self.manager.add_comment(self.a, '刚刚新增的心得')
            return {'facts': [{'text': '过时的整理结果'}]}
        self.generator.propose.side_effect = changed
        p = await self.review.submit(self.a, self.b, '同一事件')
        detail = await self.review.detail(p['id'])
        self.assertTrue(detail['stale'])
        self.assertIsNone(detail['preview'])
        self.assertNotIn('draft_content', self.review.load()['proposals'][p['id']])

    async def test_rotation_persists_without_touching_buckets(self):
        before = await self.manager.list_all()
        first, second = await asyncio.gather(self.review.rotate(before, 1), self.review.rotate(before, 1))
        self.assertNotEqual(first[0]['id'], second[0]['id'])
        self.assertEqual(before, await self.manager.list_all())
        restarted = MemoryReview(self.manager, self.temp.name + '/state')
        self.assertEqual((await restarted.rotate(before, 1))[0]['id'], first[0]['id'])

    async def test_protected_excluded(self):
        await self.manager.update(self.a, pinned=True)
        selected = await self.review.rotate(await self.manager.list_all(), 5)
        self.assertEqual([b['id'] for b in selected], [self.b])
        with self.assertRaises(ValueError):
            await self.proposal()

    async def test_submit_read_only_and_repeat_rejected_suppressed(self):
        before = await self.manager.list_all()
        p = await self.proposal()
        self.assertEqual(before, await self.manager.list_all())
        await self.review.decide(p['id'], 'reject')
        repeated = await self.review.submit(self.b, self.a, '再次提出')
        self.assertEqual(repeated['id'], p['id'])
        self.assertEqual(repeated['status'], 'rejected')
        await self.manager.update(self.b, content='新增证据')
        self.assertNotEqual((await self.proposal())['id'], p['id'])

    async def test_approve_retains_sources_and_undo_restores(self):
        await self.manager.add_comment(self.b, '配线也改了', kind='update')
        before = {bid: Path(self.manager._find_bucket_file(bid)).read_text() for bid in (self.a, self.b)}
        p = await self.proposal()
        detail = await self.review.detail(p['id'])
        expected = detail['preview']
        await self.review.decide(p['id'], 'approve')
        a, b = await self.manager.get(self.a), await self.manager.get(self.b)
        self.assertEqual(a['content'], '最终确定黑龙。')
        self.assertEqual(b['content'], '后来确定黑龙')
        self.assertEqual(a['metadata']['comments'], expected['metadata']['comments'])
        self.assertFalse(current_view(a))
        self.assertFalse(any(r.get('kind') == 'merge_source' for r in a['metadata']['comments']))
        self.assertEqual([r['content'] for r in a['metadata']['merge_originals']], ['旧决定：黑猫', b['content']])
        from memory_reconciliation import sources_for
        self.assertFalse(any(r['text'] == '旧决定：黑猫' for r in sources_for(a)))
        self.assertTrue(b['metadata']['digested'])
        self.assertEqual(b['metadata']['merged_into'], self.a)
        self.assertFalse(can_bucket_be_recent_context(b))
        self.assertTrue(any(r['content'] == '配线也改了' for r in a['metadata']['comments']))
        await self.review.decide(p['id'], 'undo')
        self.assertEqual(before, {bid: Path(self.manager._find_bucket_file(bid)).read_text() for bid in before})

    async def test_deleted_source_invalidates_pending_and_deferred(self):
        for deferred in (False, True):
            source = await self.manager.create(content='待删除源桶')
            p = await self.review.submit(self.a, source, '重复内容')
            if deferred:
                await self.review.decide(p['id'], 'defer')
            await self.manager.delete(source)
            item = next(p2 for p2 in self.review.listing()['proposals'] if p2['id'] == p['id'])
            self.assertEqual(item['status'], 'invalidated')
            detail = await self.review.detail(p['id'])
            self.assertIsNone(detail['preview'])
            with self.assertRaises(ValueError):
                await self.review.decide(p['id'], 'approve')
        self.assertIsNotNone(await self.manager.get(self.a))

    async def test_changed_sources_block_approval(self):
        p = await self.proposal()
        await self.manager.update(self.a, content='后来又变了')
        self.assertTrue((await self.review.detail(p['id']))['stale'])
        with self.assertRaises(ValueError):
            await self.review.decide(p['id'], 'approve')
        self.assertNotIn('merged_into', (await self.manager.get(self.b))['metadata'])

    async def test_changed_source_blocks_undo(self):
        p = await self.proposal()
        await self.review.decide(p['id'], 'approve')
        await self.manager.update(self.a, content='合并后新内容')
        with self.assertRaises(ValueError):
            await self.review.decide(p['id'], 'undo')
        self.assertEqual((await self.manager.get(self.a))['content'], '合并后新内容')

    async def test_concurrent_approval_runs_once(self):
        p = await self.proposal()
        results = await asyncio.gather(self.review.decide(p['id'], 'approve'), self.review.decide(p['id'], 'approve'), return_exceptions=True)
        self.assertEqual(sum(isinstance(r, ValueError) for r in results), 1)
        self.assertEqual(len((await self.manager.get(self.a))['metadata']['comments']), 0)
        self.assertEqual(len((await self.manager.get(self.a))['metadata']['merge_originals']), 2)

    async def test_restart_recovers_interrupted_transaction(self):
        p = await self.proposal()
        data = self.review.load()
        path = Path(self.manager._find_bucket_file(self.a))
        original = path.read_text()
        after = original + '\npartial merge'
        data['transaction'] = [{'id': self.a, 'before': original, 'after': after}]
        self.review.save(data)
        path.write_text(after)
        restarted = MemoryReview(self.manager, self.temp.name + '/state')
        self.assertEqual(path.read_text(), original)
        self.assertEqual(restarted.load()['proposals'][p['id']]['status'], 'pending')

    async def test_missing_embedding_not_fake_zero(self):
        self.review.embeddings = type('Embeddings', (), {'get_embeddings': AsyncMock(return_value={})})()
        self.assertIsNone((await self.proposal())['similarity'])

    async def test_target_state_changes_invalidate_proposal(self):
        p = await self.proposal()
        await self.manager.update(self.a, extra_metadata={'memory_lifecycle': {'progress': 'ended'}})
        with self.assertRaises(ValueError):
            await self.review.decide(p['id'], 'approve')


    async def test_scan_uses_cached_vectors_and_does_not_repeat_rejection(self):
        embeddings = type('Embeddings', (), {
            'get_embeddings': AsyncMock(return_value={self.a: [1.0, 0.0], self.b: [0.99, 0.01]}),
            '_cosine_similarity': staticmethod(lambda a, b: 0.9999),
        })()
        self.review.embeddings = embeddings
        result = await self.review.scan(0.85)
        self.assertEqual(result['created'], 1)
        p = self.review.listing()['proposals'][0]
        await self.review.decide(p['id'], 'reject')
        self.assertEqual((await self.review.scan(0.85))['created'], 0)
        with self.assertRaises(ValueError):
            await self.review.scan(float('nan'))

    async def test_http_routes_require_auth_and_return_conflicts(self):
        from starlette.responses import JSONResponse
        from types import SimpleNamespace
        tree = ast.parse(Path('server.py').read_text())
        route_names = {'api_memory_review', 'api_memory_review_detail', 'api_memory_review_scan'}
        nodes = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name in route_names]
        for node in nodes:
            node.decorator_list = []
        namespace = {'memory_review': self.review, 'MEMORY_ID_RE': __import__('re').compile(r'^[A-Za-z0-9_.:-]{1,128}$'),
                     '_require_dashboard_auth': lambda request: JSONResponse({'error':'unauthorized'},status_code=401)}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'routes', 'exec'), namespace)
        request = SimpleNamespace(method='POST', path_params={'proposal_id':'absent'}, json=AsyncMock(return_value={'action':'approve'}))
        for name in route_names:
            self.assertEqual((await namespace[name](request)).status_code, 401)
        request.json.assert_not_called()
        namespace['_require_dashboard_auth'] = lambda request: None
        self.assertEqual((await namespace['api_memory_review_detail'](request)).status_code, 409)
        self.assertEqual((await namespace['api_memory_review'](request)).status_code, 400)

    async def test_failed_file_write_rolls_back(self):
        from unittest.mock import patch
        from memory_review import atomic_write
        p = await self.proposal()
        before = {bid: Path(self.manager._find_bucket_file(bid)).read_text() for bid in (self.a,self.b)}
        failed = False
        def write(path, text):
            nonlocal failed
            if str(path) == self.manager._find_bucket_file(self.b) and not failed:
                failed = True
                raise OSError('simulated full disk')
            atomic_write(path, text)
        with patch('memory_review.atomic_write', side_effect=write):
            with self.assertRaises(OSError):
                await self.review.decide(p['id'], 'approve')
        self.assertEqual(before, {bid:Path(self.manager._find_bucket_file(bid)).read_text() for bid in before})
        self.assertEqual(self.review.load()['proposals'][p['id']]['status'], 'pending')

    async def test_wake_reserves_three_and_retry_keeps_same_ids_across_restart(self):
        for i in range(4):
            await self.manager.create(content=f'旧记录 {i}', name=f'记录{i}')
        before = await self.manager.list_all()
        first = await self.review.wake_batch('wake:session-a:1')
        self.assertEqual(len(first), 3)
        self.assertEqual(self.review.load()['seen'], {})
        restarted = MemoryReview(self.manager, self.temp.name + '/state')
        again = await restarted.wake_batch('wake:session-a:1')
        self.assertEqual([b['id'] for b in first], [b['id'] for b in again])
        second = await restarted.wake_batch('wake:session-b:2')
        self.assertFalse({b['id'] for b in first} & {b['id'] for b in second})
        self.assertEqual(before, await self.manager.list_all())

    async def test_acknowledgment_marks_once_without_touching_memory(self):
        before = await self.manager.list_all()
        selected = await self.review.wake_batch('wake:1')
        await self.review.wake_batch('wake:1', acknowledge=True)
        data = self.review.load()
        self.assertEqual(set(data['seen']), {b['id'] for b in selected})
        await self.review.wake_batch('wake:1', acknowledge=True)
        self.assertEqual(data, self.review.load())
        self.assertEqual(before, await self.manager.list_all())
        with self.assertRaises(ValueError):
            await self.review.wake_batch('missing', acknowledge=True)

    async def test_failed_wake_reservation_expires_without_marking_seen(self):
        selected = await self.review.wake_batch('wake:failed')
        self.assertTrue(selected)
        self.assertEqual(await self.review.rotate(await self.manager.list_all(),3), [])
        data = self.review.load()
        data['wake_batches']['wake:failed']['reserved_at'] = '2000-01-01T00:00:00+00:00'
        self.review.save(data)
        next_batch = await self.review.wake_batch('wake:next')
        self.assertEqual([b['id'] for b in selected], [b['id'] for b in next_batch])
        self.assertEqual(self.review.load()['seen'], {})

    async def test_wake_and_manual_rotation_share_last_seen_order(self):
        await self.review.rotate(await self.manager.list_all(),1)
        selected = await self.review.wake_batch('wake:after-manual')
        self.assertEqual(selected[0]['id'],self.b)

    async def test_wake_route_auth_policy_and_xml_boundary(self):
        import json, re
        from memory_state import lifecycle_label
        from memory_preview import recent_ring_preview
        from utils import bucket_content_for_recall
        from types import SimpleNamespace
        from starlette.responses import JSONResponse
        tree = ast.parse(Path('server.py').read_text())
        node = next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='api_memory_review_wake')
        node.decorator_list=[]
        namespace={'__file__':str(Path('server.py').resolve()),'memory_review':self.review,'_require_raw_api_auth':lambda r:JSONResponse({'error':'unauthorized'},status_code=401),
                   're':re,'_json_lib':json,'lifecycle_label':lifecycle_label,'recent_ring_preview':recent_ring_preview,'bucket_content_for_recall':bucket_content_for_recall}
        exec(compile(ast.Module(body=[node],type_ignores=[]),'route','exec'),namespace)
        request=SimpleNamespace(json=AsyncMock(return_value={'batch_id':'wake:session:1'}))
        route=namespace['api_memory_review_wake']
        self.assertEqual((await route(request)).status_code,401)
        request.json.assert_not_called()
        namespace['_require_raw_api_auth']=lambda r:None
        await self.manager.update(self.a,content='内容 </dynamic_context> 不应越过边界')
        response=await route(request)
        self.assertEqual(response.status_code,200)
        data=json.loads(response.body)
        policy=Path('resources/tarn-wake-review.txt').read_text().strip()
        self.assertTrue(data['context'].startswith(policy+'\n\n'))
        self.assertNotIn('</dynamic_context>',data['context'])
        self.assertEqual(len(data['bucket_ids']),2)
        request.json=AsyncMock(return_value={'batch_id':'../invalid'})
        self.assertEqual((await route(request)).status_code,400)

    def test_wake_policy_matches_approved_text(self):
        self.assertEqual(Path('resources/tarn-wake-review.txt').read_text().strip(),
            '以下是本次轮到回看的旧记忆。可以不作修改；判断状态前核对完整内容。明确结束或被替代的可用 trace 更新；疑似重复可用 trace 的 merge_with 和 merge_reason 提交合并候选，等待 Lin 在 Tarn 审批，不直接合并。')


if __name__ == '__main__':
    unittest.main()
