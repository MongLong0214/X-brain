"""Status intent and query-time work regressions; only disposable fixtures."""
import json
from unittest.mock import patch

from test_embeddings import vector
from test_invariants import Fixture, xb


class Round9Tests(Fixture):
    def test_terse_and_role_independent_work_updates(self):
        for prompt in ('CEO 답 기다림', '보고 작성 중', '작업 진행 중이야',
                       'Working on the report now.', 'Deploying the fix.',
                       'Waiting on the maintainer.', '팀장님 검토 대기 중'):
            self.assertFalse(xb.attach_intent(prompt), prompt)

    def test_status_chatter_never_opens_database_or_embeds(self):
        self.row(tags=['ceo', 'report', 'channel', 'review', 'deploy'])
        prompts = ('CEO 답 기다림', '보고 작성 중', '작업 진행 중이야',
                   'Working on the report now.', 'Deploying the fix.',
                   'Waiting on the maintainer.', '팀장님 검토 대기 중')
        with patch.object(xb, 'db_ro') as opened, patch.object(xb, 'embed_texts') as embed:
            for prompt in prompts:
                with self.subTest(prompt=prompt):
                    self.assertEqual(self.hook({'prompt': prompt}), '')
                    self.assertEqual(xb.hook_hits.last['kept'], 0)
            opened.assert_not_called()
            embed.assert_not_called()
        records = [json.loads(line) for line in xb.HOOK_LOG.read_text().splitlines()]
        self.assertEqual(len(records), len(prompts))
        self.assertTrue(all(r['ids'] == [] and r['passed'] == 0 for r in records))

    def test_subject_questions_survive_status_preambles(self):
        self.row(tags=['memory'], summary='Agent memory recovery')
        self.con.execute(xb.INDEX_SCHEMA)
        row = self.getrow()
        self.con.execute('INSERT INTO search_embeddings VALUES (?,?,?,?,?,?)',
                         ('1', xb.INDEX_VERSION, xb.source_fingerprint(row),
                          vector().tobytes(), vector().tobytes(), xb.prepared_terms(row)))
        self.con.commit()
        for query in (
            'CEO 답 기다리는 중. 에이전트 memory 복구는 어떻게 설계해?',
            '배포는 끝났어. Memory recovery 방법 알려줘',
            'Report sent. How should we design agent memory recovery?',
            'I am waiting for review; explain persistent agent memory.',
        ):
            with self.subTest(query=query), patch.object(xb, 'embed_texts', return_value=[vector()]):
                self.assertEqual(self.ids(query), ['1'])
        for query in ('Claude 공식 교재를 GitHub에서 보고 싶어',
                      'AI가 Blender 렌더 기다리는 시간이 너무 길어. 더 빠른 반복 제작 툴 있어?',
                      'What did the CEO say about agent interfaces?',
                      'How should a worker recover while waiting for a reply?'):
            self.assertTrue(xb.attach_intent(query), query)

    def test_partial_index_keeps_unindexed_lexical_fallback(self):
        self.row('1', tags=['voice'], summary='Voice conversations')
        self.row('2', tags=['blender'], summary='Blender rendering')
        self.con.execute(xb.INDEX_SCHEMA)
        self.con.execute('INSERT INTO search_embeddings VALUES (?,?,?,?,?,?)',
                         ('1', xb.INDEX_VERSION, xb.source_fingerprint(self.getrow('1')),
                          vector().tobytes(), vector().tobytes(), None))
        self.con.commit()
        with patch.object(xb, 'embed_texts', side_effect=TimeoutError):
            self.assertEqual(self.ids('blender'), ['2'])
        # A corrupt indexed vector must not remove that row from fallback.
        self.con.execute("UPDATE search_embeddings SET source_vector=x'00'")
        with patch.object(xb, 'embed_texts') as embed:
            self.assertEqual(self.ids('voice'), ['1'])
            embed.assert_not_called()

    def test_query_inflections_preserve_ambiguous_and_known_nouns(self):
        self.row('1', tags=['별사탕'], summary='별사탕으로')
        self.assertEqual(self.ids('별사탕'), ['1'])
        # Do not strip an ambiguous single-character particle or a known noun.
        self.con.execute("UPDATE tweets SET summary='별사탕이' WHERE id='1'")
        self.con.commit()
        self.assertEqual(self.ids('별사탕'), [])
        self.con.execute("UPDATE tweets SET summary='별사탕으로' WHERE id='1'")
        self.row('2', tags=['별사탕으로'], summary='별사탕으로')
        self.assertEqual(self.ids('별사탕'), [])
