"""Synthetic semantic-index regressions. No model, live data or network."""
import os
os.environ["XB_RERANK"] = "http://127.0.0.1:1"  # tests never reach a real reranker
os.environ["XB_CONFIG"] = os.devnull  # nor read this machine's settings
import argparse
import urllib.request
from array import array
import contextlib
import io
import json
import math
import random
from unittest.mock import patch
from test_invariants import Fixture, xb


def vector(cosine=1.0):
    return array('f', [cosine, math.sqrt(1-cosine*cosine)] + [0.0]*1022)


class EmbeddingTests(Fixture):
    def index(self, ident='1', cosine=1.0):
        self.con.execute(xb.INDEX_SCHEMA)
        blob = vector(cosine).tobytes()
        self.con.execute('''INSERT OR REPLACE INTO search_embeddings
                         (id,version,fingerprint,summary_vector,source_vector) VALUES (?,?,?,?,?)''',
                         (ident, xb.INDEX_VERSION, xb.source_fingerprint(self.getrow(ident)), blob, blob))
        self.con.commit()

    def semantic(self, query):
        with patch.object(xb, 'embed_texts', return_value=[vector()]):
            return self.ids(query)

    def ranked(self, query):
        # Ranking only: the hook adds its own confidence gate (hook_confident).
        with patch.object(xb, 'embed_texts', return_value=[vector()]):
            return [r['id'] for _, _, r in xb.rank(self.con, query)[1]][:1]

    def test_paraphrase_recall_without_literal_metadata_overlap(self):
        self.row(tags=['voice'], summary='Live speech conversations with a local voice model')
        self.index()
        query = '컴퓨터랑 말로 서로 얘기하고 싶어'
        self.assertEqual(xb.lexical_rank(self.con, query)[1], [])
        self.assertEqual(self.semantic(query), ['1'])

    def test_names_and_unsupported_metadata_cannot_be_bypassed(self):
        self.row(tags=['blender', 'remotion'], summary='blender')
        self.index()
        self.assertEqual(self.semantic('blender remotion'), [])
        self.reset_rows()
        self.row(tags=['alpha', 'bravo'], summary='alpha')
        self.index()
        self.assertEqual(self.semantic('alpha bravo'), [])

    def test_urls_and_category_alone_are_not_source_evidence(self):
        self.row(summary='', text='HTTPS://blender')
        self.index()
        self.assertEqual(self.semantic('blender'), [])
        self.con.execute("UPDATE tweets SET tags='[\"blender\"]', summary='blender', text=''")
        self.con.commit(); self.index()
        self.assertEqual(self.semantic('blender'), [])

    def test_indexing_omits_unsubstantiated_labels(self):
        self.row(tags=['blender', 'remotion'], keywords=['unrelated-quantum'], summary='blender')
        for text in xb.embedding_texts(self.getrow()):
            self.assertIn('blender', text)
            self.assertNotIn('remotion', text)
            self.assertNotIn('quantum', text)

    def test_weak_semantic_candidate_abstains(self):
        self.row(tags=['voice'], summary='voice conversations'); self.index(cosine=.3)
        self.assertEqual(self.semantic('컴퓨터랑 말로 서로 얘기하고 싶어'), [])

    def test_separated_dense_leader_needs_no_lexical_overlap(self):
        self.row('1', tags=['voice'], summary='Live speech conversations')
        self.row('2', tags=['animation'], summary='Animated drawings')
        self.index('1', cosine=.59); self.index('2', cosine=.48)
        query = '컴퓨터랑 말로 서로 얘기하고 싶어'
        self.assertEqual(xb.lexical_rank(self.con, query)[1], [])
        self.assertEqual(self.ranked(query), ['1'])

    def test_close_dense_candidates_do_not_earn_a_margin_pass(self):
        self.row('1', tags=['voice'], summary='Live speech conversations')
        self.row('2', tags=['audio'], summary='Audio conversations')
        self.index('1', cosine=.59); self.index('2', cosine=.58)
        self.assertEqual(self.semantic('컴퓨터랑 말로 서로 얘기하고 싶어'), [])

    def test_vetoed_runner_up_still_counts_against_dense_margin(self):
        self.row('1', tags=['blender'], summary='Blender pictures')
        self.row('2', tags=['voice'], summary='Voice conversations')
        self.index('1', cosine=.59); self.index('2', cosine=.58)
        query = 'Blender grocery shopping dinner menu pictures'
        self.assertEqual(xb.lexical_rank(self.con, query)[1], [])
        self.assertEqual(self.semantic(query), [])

    def test_translated_metadata_is_not_a_dense_intent_conflict(self):
        self.row('1', tags=['security'], summary='A vulnerability lets attackers execute arbitrary code')
        self.row('2', tags=['voice'], summary='Voice conversations')
        self.index('1', cosine=.70); self.index('2', cosine=.45)
        self.assertEqual(self.ranked('security vulnerability patch'), ['1'])
        self.index('2', cosine=.69)
        self.assertEqual(self.ranked('security vulnerability patch'), ['2'])

    def test_hook_stays_silent_on_weak_evidence(self):
        self.row('1', tags=['voice'], summary='Live speech conversations')
        self.row('2', tags=['animation'], summary='Animated drawings')
        self.index('1', cosine=.59); self.index('2', cosine=.48)
        query = '컴퓨터랑 말로 서로 얘기하고 싶어'
        self.assertEqual(self.ranked(query), ['1'])
        self.assertEqual(self.semantic(query), [])  # 0.69 < HOOK_SCORE, no shared words
        self.index('1', cosine=.72)
        self.assertEqual(self.semantic(query), ['1'])

    def test_lexical_fallback_needs_rare_shared_words(self):
        # No index: scores are lexical weights, not cosines, so only rarity can pass the hook.
        self.row('1', tags=['3d', 'blender'], summary='Blender geometry nodes tutorial')
        for i in range(2, 152):
            self.row(str(i), tags=['other', 'cooking'], summary=f'Cooking recipe number {i}')
        with patch.object(xb, 'HOOK_RARITY', 9.0):
            self.assertEqual(self.ids('blender'), [])
            self.assertEqual(self.ids('blender geometry nodes tutorial'), ['1'])

    def test_prose_feedback_abstains_before_embedding(self):
        self.row(tags=['seo', 'style'], summary='SEO prose voice style sentence reads')
        self.index()
        with patch.object(xb, 'embed_texts') as embed:
            for prompt in ('I like the way this reads.',
                           'This paragraph sounds too formal.',
                           'The voice of this draft is too cheerful.',
                           'Just soften the tone.',
                           '문체만 좀 바꿔', '이 문장 말투가 과해',
                           'Nice work. Keep going.', 'README 줄바꿈 바꿔'):
                with self.subTest(prompt=prompt):
                    self.assertEqual(self.ids(prompt), [])
        embed.assert_not_called()
        for prompt in ('How can we keep brand tone consistent across multilingual content?',
                       'AI UI colours look the same; find palette design resources',
                       'How does copy-on-write memory make concurrent reads safe?',
                       'How should we save the worker task log for recovery?',
                       'Build a real-time voice conversation model'):
            self.assertTrue(xb.attach_intent(prompt), prompt)

    def test_query_timeout_allows_queueing_below_hook_deadline(self):
        self.row(); self.index()
        with patch.object(xb, 'embed_texts', return_value=[vector()]) as embed:
            self.assertEqual(self.ids('blender'), ['1'])
        self.assertGreater(embed.call_args.kwargs['timeout'], .3)
        self.assertLessEqual(embed.call_args.kwargs['timeout'], 1.5)

    def test_offline_fallback_uses_corroborated_pair_not_untranslated_label(self):
        self.row(tags=['security', 'vulnerability', 'patch'],
                 summary='A vulnerability needs a patch')
        self.index()
        with patch.object(xb, 'embed_texts', side_effect=TimeoutError):
            self.assertEqual(self.ids('security vulnerability patch'), ['1'])
        # A single corroborated word cannot excuse unsupported metadata.
        self.con.execute("UPDATE tweets SET summary='A patch is available'")
        self.con.commit()
        self.assertEqual(self.ids('security vulnerability patch'), [])

    def test_missing_stale_and_wrong_version_index_need_no_http(self):
        self.row()
        with patch.object(xb, 'embed_texts') as embed:
            self.assertEqual(self.ids('blender'), ['1'])
            self.index()
            self.con.execute("UPDATE tweets SET text='changed content'"); self.con.commit()
            self.assertEqual(self.ids('blender'), ['1'])
            self.index()
            self.con.execute("UPDATE search_embeddings SET version='old'"); self.con.commit()
            self.assertEqual(self.ids('blender'), ['1'])
        embed.assert_not_called()

    def test_bad_vector_is_quarantined(self):
        self.row('a', tags=['voice'], summary='voice conversations')
        self.row('b', tags=['voice'], summary='voice conversations')
        self.index('a'); self.index('b')
        for blob in (b'broken', vector().tobytes()[:-1], array('f', [float('nan')]*1024).tobytes(),
                     array('f', [float('inf')]*1024).tobytes(), array('f', [0.0]*1024).tobytes()):
            self.con.execute('UPDATE search_embeddings SET summary_vector=? WHERE id=?', (blob, 'a'))
            self.con.commit()
            self.assertEqual(self.semantic('컴퓨터랑 말로 서로 얘기하고 싶어'), ['b'])

    def test_model_failure_falls_back_without_db_writes(self):
        self.row(); self.index(); before = xb.DB.read_bytes()
        for failure in (TimeoutError(), ValueError('bad response'), OSError('offline')):
            with patch.object(xb, 'embed_texts', side_effect=failure):
                self.assertEqual(self.ids('blender'), ['1'])
        self.assertEqual(xb.DB.read_bytes(), before)

    def test_operational_requests_never_call_model(self):
        self.row(); self.index()
        with patch.object(xb, 'embed_texts') as embed:
            for query in ('review 통과했으니 pr 올려', 'open this link',
                          'Can you check the logs?', 'rag 변수명을 rename 하자'):
                self.assertEqual(self.ids(query), [])
        embed.assert_not_called()

    def test_progress_and_literal_edits_abstain_even_with_strong_matches(self):
        self.row(tags=['blender', 'memory', 'animation', 'voice'],
                 summary='Blender animation memory voice cloning studio pre-commit hooks')
        self.index()
        prompts = (
            'How far along is the agent memory migration?',
            'Blender 작업 완료 여부만 답해',
            'Has Blender finished the animation export yet?',
            '아까 음성 합성 끝난 거야?',
            '그 animation 아직 돌고 있어?',
            'Commit the animation changes we just made',
            "Save this chat as 'agent memory'",
            "'Blender renders slowly'에 공감한다고 답장해",
            "What's the word count of 'local voice cloning studio'?",
            'Just print the path of the animation output',
            'Switch to the blender-animation branch',
            "저 파일의 'pre-commit hooks' 부분에 쉼표만 추가",
            'Sounds good to me',
            'Do not attach saved posts about Blender',
            '북마크 참고는 빼고 memory 코드를 봐',
        )
        with patch.object(xb, 'embed_texts') as embed:
            for prompt in prompts:
                with self.subTest(prompt=prompt):
                    self.assertEqual(self.ids(prompt), [])
        embed.assert_not_called()

    def test_design_questions_keep_status_and_operation_vocabulary(self):
        self.row(tags=['memory', 'state', 'recovery'],
                 summary='Agent memory state recovery restart progress monitoring design')
        self.index()
        for prompt in (
            'How should an agent recover its task state after a restart?',
            '작업 상태 복구와 에이전트 메모리를 어떻게 설계할까',
            'Design progress monitoring for long-running agent jobs',
            'How should memory deletion stop a worker from recreating a forgotten fact?',
            'The worker has completed requests but loses task state after restart; how should recovery work?',
        ):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.semantic(prompt), ['1'])

    def test_incremental_index_refreshes_changed_source(self):
        self.row(); args = argparse.Namespace(all=False, limit=0)
        with patch.object(xb, 'embed_texts', side_effect=lambda t, timeout=30: [vector() for _ in t]) as embed:
            with contextlib.redirect_stdout(io.StringIO()):
                xb.cmd_embed(args); xb.cmd_embed(args)
                self.assertEqual(embed.call_count, 2)  # the post's two views, and the whole of it
                self.con.execute("UPDATE tweets SET text='new source evidence'"); self.con.commit()
                xb.cmd_embed(args)
                self.assertEqual(embed.call_count, 4)
        self.assertEqual(self.semantic('blender'), ['1'])

    def test_cached_tokens_preserve_ranking_and_invalid_cache_falls_back(self):
        self.row('1', tags=['blender'], summary='Blender rendering lighting')
        self.row('2', tags=['blender'], summary='Blender camera rendering')
        self.index('1'); self.index('2')
        def ranked():
            return [(n, s, r['id']) for n, s, r in xb.lexical_rank(self.con, 'blender rendering')[1]]
        expected = ranked()
        for ident in ('1', '2'):
            self.con.execute('UPDATE search_embeddings SET terms=? WHERE id=?',
                             (xb.prepared_terms(self.getrow(ident)), ident))
        self.con.commit()
        self.assertEqual(ranked(), expected)
        self.con.execute("UPDATE tweets SET summary='unrelated topic', text='' WHERE id='1'")
        self.con.commit()
        expected = [(n, s, r['id']) for n, s, r in
                    xb.lexical_rank(self.con, 'blender rendering', prepared={})[1]]
        self.assertEqual(ranked(), expected)  # source edit invalidates cached evidence
        for invalid in ('null', '{}', '[[],null]', '[[],[1]]', '[]', '['*2000):
            self.con.execute('UPDATE search_embeddings SET terms=?', (invalid,))
            self.con.commit()
            self.assertEqual(ranked(), expected)

    def test_invalid_query_vectors_rejected(self):
        for value in (None, {}, [], [1.0]*1023, [True]*1024, [float('nan')]*1024,
                      [float('inf')]*1024, [1e308]*1024, [0.0]*1024):
            with self.assertRaises(ValueError):
                xb.unit_vector(value)

    def test_vector_similarity_matches_direct_dot_product(self):
        rng = random.Random(20261202)
        for _ in range(60):
            query = xb.unit_vector([rng.uniform(-1, 1) for _ in range(1024)])
            v = xb.unit_vector([rng.uniform(-1, 1) for _ in range(1024)])
            # Exercise norm variation accepted by the stored-vector validator,
            # opposing vectors and exact self matches, not only random near-zero dots.
            for candidate in (v, query, array('f', (-x for x in query)),
                              array('f', (x * 1.002 for x in v))):
                actual = xb.vector_similarity(query, candidate, math.hypot(*query)**2)
                expected = math.fsum(a*b for a,b in zip(query,candidate))
                self.assertAlmostEqual(actual, expected, places=12)

    def test_loopback_transport_no_proxy_and_bounded_read(self):
        for url in ('https://localhost', 'http://localhost.evil.test', 'http://example.com'):
            with patch.object(xb, 'OLLAMA', url), patch.object(xb.urllib.request, 'build_opener') as build:
                with self.assertRaises(ValueError):
                    xb.embed_texts(['private'], timeout=.1)
                build.assert_not_called()
        with patch.object(xb.urllib.request, 'build_opener') as build:
            response = build.return_value.open.return_value.__enter__.return_value
            response.read.return_value = json.dumps({'embeddings': [list(vector())]}).encode()
            self.assertEqual(len(xb.embed_texts(['synthetic'], timeout=.1)[0]), 1024)
            self.assertEqual(build.call_args.args[0].proxies, {})
            self.assertEqual(build.return_value.open.call_args.kwargs['timeout'], .1)
            payload = json.loads(build.return_value.open.call_args.args[0].data)
            self.assertEqual(payload['keep_alive'], -1)
            self.assertIs(payload['truncate'], True)  # or one long text gets the whole request refused
            response.read.assert_called_once_with(262145)

    def test_classifier_pins_category_and_unloads(self):
        with patch.object(xb.urllib.request, 'build_opener') as build:
            response = build.return_value.open.return_value.__enter__.return_value
            response.read.return_value = json.dumps({'response': '{"category": "other"}'}).encode()
            xb.ollama('synthetic')
            payload = json.loads(build.return_value.open.call_args.args[0].data)
            self.assertEqual(payload['format']['properties']['category']['enum'], xb.CATEGORIES)
            self.assertEqual(payload['keep_alive'], '30s')

    def test_only_complete_known_korean_compounds_are_split(self):
        self.assertEqual(xb.query_terms('형식검증이'), ['formal', 'verification'])
        self.assertEqual(xb.query_terms('함수호출'), ['function', 'call'])
        self.assertEqual(xb.query_terms('검색기'), ['검색기'])
        self.assertEqual(xb.query_terms('하와이'), ['하와이'])
