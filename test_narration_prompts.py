import hashlib
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from dehydrator import Dehydrator
from reflection_engine import ReflectionEngine


class NarrationPromptTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.engine = Dehydrator({'buckets_dir': self.temp.name})
        self.complete = AsyncMock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='[]'))]))
        self.engine.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=self.complete)))
        self.engine.api_available = True

    async def test_active_requests_keep_narrator_and_do_not_force_configured_names(self):
        for method in ('_api_dehydrate', '_api_direct_bucket_capsule', '_api_analyze', '_api_digest'):
            await getattr(self.engine, method)('我先抱着ta，说了我自己怎么看ta。')
            prompt = self.complete.call_args.kwargs['messages'][0]['content']
            self.assertIn('不得将“我”改写为“用户”“对方”、模型名字或第三人称', prompt)
            self.assertIn('不猜测身份', prompt)
            self.assertNotIn('请写作 Che', prompt)
            self.assertNotIn('只有整理成客观事实时才写作', prompt)
        reflection = ReflectionEngine.__new__(ReflectionEngine)
        reflection.identity = self.engine.identity
        prompt = reflection._diary_memory_prompt()
        self.assertIn('不得将“我”改写为“用户”“对方”、模型名字或第三人称', prompt)
        self.assertNotIn('请写作 Che', prompt)

    async def test_legacy_summaries_are_not_reused_or_deleted(self):
        text = '我先抱着ta，说了我自己怎么看ta。' * 40
        legacy_keys = [text, 'direct-bucket-capsule-v1\n' + text]
        with sqlite3.connect(self.engine.cache_db_path) as conn:
            for key in legacy_keys:
                conn.execute('INSERT INTO dehydration_cache (content_hash,summary,model) VALUES (?,?,?)',
                             (hashlib.sha256(key.encode()).hexdigest(), '对方抱着用户。', 'old'))
        self.engine._api_dehydrate = AsyncMock(return_value='我先抱着ta。')
        self.engine._api_direct_bucket_capsule = AsyncMock(return_value='我说了我自己怎么看ta。')
        for method in ('dehydrate', 'dehydrate_direct_capsule'):
            result = await getattr(self.engine, method)(text)
            self.assertNotIn('用户', result)
            self.assertIn('我', result)
            self.assertEqual(await getattr(self.engine, method)(text), result)
        self.engine._api_dehydrate.assert_awaited_once()
        self.engine._api_direct_bucket_capsule.assert_awaited_once()
        self.engine.invalidate_cache(text)
        self.assertIsNone(self.engine._get_cached_summary(text))
        with sqlite3.connect(self.engine.cache_db_path) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM dehydration_cache WHERE model=?', ('old',)).fetchone()[0], 2)


if __name__ == '__main__':
    unittest.main()
