"""Synthetic regressions; all database and hook log access stays in temporary directories."""
import importlib.util
import json
import os
os.environ["XB_RERANK"] = "http://127.0.0.1:1"  # tests never reach a real reranker
os.environ["XB_CONFIG"] = os.devnull  # nor read this machine's settings
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).with_name("xb.py").resolve()
spec = importlib.util.spec_from_file_location("xb_under_test", SOURCE)
xb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(xb)
FAILURE = ('Help me reply to this X comment: "Did you tune the score bar by hand? '
           '7 of 9 staying silent... never gets in the way."')


class SearchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=SOURCE.parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, value in {"DATA": self.root, "DB": self.root / "xb.sqlite",
                            "VAULT": self.root / "vault", "HOOK_LOG": self.root / "hook_log.jsonl",
                            "HOOK_RARITY": 0.0}.items():
            p = patch.object(xb, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.con = sqlite3.connect(xb.DB)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(xb.SCHEMA)
        self.addCleanup(self.con.close)

    def row(self, ident, *, tags=(), keywords=(), text="", summary=None, **extra):
        if summary is None:
            summary = " ".join([*tags, *keywords])
        data = dict(id=ident, tags=json.dumps(["other", *tags]), keywords=json.dumps(keywords),
                    text=text, summary=summary, username="fictional", created_at="2026-01-01",
                    url="https://example.invalid/" + ident, links="[]")
        data.update(extra)
        self.con.execute(f"INSERT INTO tweets ({','.join(data)}) VALUES ({','.join('?' for _ in data)})",
                         list(data.values()))
        self.con.commit()

    def hits(self, query):
        return [r["id"] for r in xb.hook_hits(self.con, query)]

    def run_cli(self, *args, stdin="", env=None):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("XB_")}
        clean.update(XB_DATA=str(self.root), XB_VAULT=str(self.root / "vault"), XB_HOOK_RARITY="0",
                     XB_HOOK_LOG=str(self.root / "hook_log.jsonl"),
                     PYTHONDONTWRITEBYTECODE="1")
        clean.update(env or {})
        return subprocess.run([sys.executable, str(SOURCE), *args], input=stdin,
                              capture_output=True, text=True, env=clean, timeout=5)

    def test_failure_prompt_and_raw_prose_do_not_supply_topic_evidence(self):
        self.row("incidental", tags=["infographic"], keywords=["channel"],
                 text="bar hand never tune score reply comment " * 20)
        for query in (FAILURE, "bar hand never", "score bar tune", "reply comment"):
            self.assertEqual(self.hits(query), [])
            self.assertEqual(xb.search_text(query), "no matching bookmarks")
        result = self.run_cli("hook", stdin=json.dumps({"prompt": FAILURE}))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertNotIn(FAILURE, xb.HOOK_LOG.read_text())

    def test_topic_fields_and_query_coverage(self):
        self.row("topic", tags=["blender", "animation"])
        self.assertEqual(self.hits("blender animation"), ["topic"])
        self.assertEqual(self.hits("Blender grocery shopping list dinner menu"), [])
        self.assertEqual(self.hits("blender animation weather forecast rain snow grocery shopping dinner menu"), [])
        self.assertEqual(self.hits("please check the current system and handle this problem"), [])

    def test_one_complete_topic_survives_inflected_requests(self):
        self.row("notes", tags=["obsidian"])
        self.row("clips", tags=["shorts"])
        self.row("motion", tags=["remotion"])
        for query, expected in (("Obsidian에 연결해줘", "notes"),
                                ("옵시디언 볼트 관리해줘", "notes"),
                                ("쇼츠를 만들어줘", "clips"),
                                ("Remotion으로 만들어줘", "motion")):
            with self.subTest(query=query):
                self.assertEqual(self.hits(query), [expected])

    def test_single_topic_needs_query_coverage_not_incidental_body_words(self):
        self.row("cache", tags=["redis"], text="Store data efficiently in Redis.")
        self.assertEqual(self.hits("Use Redis to store my grocery shopping list."), [])
        self.row("shorts", tags=["shorts"], text="Viewers stayed to watch the Short.")
        self.assertEqual(self.hits("Keep this short: checks stayed silent and that was exactly the point."), [])

    def test_noisy_tags_need_corroboration(self):
        self.row("wrong", tags=["shorts"], keywords=["shorts"],
                 text="Growing an X account by replying to followers.", summary="X 계정 성장 전략")
        self.row("right", tags=["shorts"], summary="유튜브 쇼츠 전략")
        self.assertEqual(self.hits("쇼츠를 만들어줘"), ["right"])

    def test_broad_phrase_cannot_veto_a_more_specific_topic(self):
        self.row("thumbnail", tags=["youtube"], keywords=["썸네일"])
        self.row("shorts-a", tags=["youtube", "shorts"], keywords=["YouTube Shorts"])
        self.row("shorts-b", tags=["youtube", "shorts"], keywords=["YouTube Shorts"])
        self.assertEqual(self.hits("YouTube shorts 썸네일을 고쳐줘"), ["thumbnail"])

    def test_bilingual_topic_labels_share_evidence(self):
        self.row("video", tags=["video", "automation"], keywords=["workflow"])
        for query in ("비디오 자동 제작해줘", "영상 자동화 워크플로우", "video automation workflow"):
            with self.subTest(query=query):
                self.assertEqual(self.hits(query), ["video"])

    def test_activity_does_not_replace_requested_subject(self):
        self.row("rag", tags=["rag"], keywords=["검색", "설계"])
        self.row("other", tags=["gemini"], keywords=["검색", "설계"])
        self.assertEqual(self.hits("RAG 검색 설계"), ["rag"])

    def test_log_environment_override(self):
        self.row("topic", tags=["remotion"])
        target = self.root / "isolated.jsonl"
        result = self.run_cli("hook", stdin=json.dumps({"prompt": "Remotion으로 만들어줘"}),
                              env={"XB_HOOK_LOG": str(target)})
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertIn("topic", result.stdout)
        self.assertEqual(json.loads(target.read_text())["ids"], [xb.log_id("topic")])
        self.assertFalse(xb.HOOK_LOG.exists())

    def test_operational_followups_remain_silent_with_matching_metadata(self):
        self.row("ops", tags=["sqlite", "mcp"], keywords=["진행해", "count", "status"],
                 text="SQLite MCP count output status reconnection 진행해 숫자 결과 출력")
        for prompt in ("네 진행해 주세요", "그래, 계속해줘", "sqlite 건수만 보여줘",
                       "MCP 연결 status only", "SQLite: print only the count"):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.hits(prompt), [])

    def test_cross_language_body_corroborates_metadata(self):
        self.row("source", tags=["docker"], keywords=["container", "server"],
                 summary="", text="Docker contenedores servidores")
        self.assertEqual(self.hits("도커 컨테이너 서버"), ["source"])
        self.row("algorithm", keywords=["data", "structure", "algorithm"],
                 summary="", text="数据结构 算法")
        self.assertEqual(self.hits("데이터 구조 알고리즘"), ["algorithm"])

    def test_names_cannot_be_replaced_by_weaker_overlap(self):
        self.row("topic", tags=["paperqa2", "research-tool"], keywords=["PDF"])
        self.row("other", tags=["research", "pdf"], keywords=["tool", "search"])
        self.assertEqual(self.hits("PaperQA2 PDF research tool"), ["topic"])
        self.assertNotIn("/other", xb.search_text("PaperQA2 PDF research tool"))

    def test_specific_phrase_is_not_replaced_by_related_product(self):
        self.row("gateway", tags=["redis", "redis-iris", "context-gateway", "tool-discovery"])
        self.row("cache", tags=["redis", "redis-iris", "semantic-cache"],
                 text="An agent receives tool definitions sent to Redis Iris.")
        query = "I want to understand how Redis Iris Context Gateway reduces the tool definitions sent to an agent."
        self.assertEqual(self.hits(query), ["gateway"])
        self.assertNotIn("/cache", xb.search_text(query))

    def test_korean_particles_preserve_topic_phrases(self):
        self.row("character", tags=["blender", "remotion"], keywords=["캐릭터 애니메이션"])
        self.row("general", tags=["blender", "remotion"], keywords=["애니메이션"])
        self.assertEqual(self.hits("블렌더와 리모션을 활용해서 캐릭터 애니메이션을 만들고 싶어."), ["character"])

    def test_metadata_fragments_do_not_displace_complete_topic_labels(self):
        self.row("a", tags=["rag"], keywords=["MeMo", "MIT", "memory model", "문서 처리"])
        self.row("b", tags=["rag"], keywords=["MeMo", "MIT", "메모리 모델", "정보 연결", "문서 처리"])
        with patch.object(xb, "HOOK_MAX", 5):
            self.assertEqual(set(self.hits("MeMo RAG memory model 문서 연결")), {"a", "b"})

    def test_english_korean_mixed_names_and_particles(self):
        self.row("topic", keywords=["블렌더", "리모션", "메모리 모델", "JavaScript", "WebAssembly"])
        for query in ("Blender Remotion", "블렌더 리모션", "Blender와 Remotion으로", "memory model",
                      "자바스크립트 웹어셈블리"):
            with self.subTest(query=query):
                self.assertEqual(self.hits(query), ["topic"])
                self.assertIn("/topic", xb.search_text(query))

    def test_word_boundaries_compounds_and_korean_names(self):
        self.row("wrong", keywords=["vector", "factory", "concursor", "재검색기"])
        self.row("right", keywords=["CTO", "Claude-Code", "C++", "제미나이", "하와이"])
        for query in ("cto", "claude-code", "C++", "gemini", "제미나이는", "하와이"):
            self.assertEqual(self.hits(query), ["right"])
        for query in ("cursor", "검색", "하와"):
            self.assertEqual(xb.search_text(query), "no matching bookmarks")

    def test_topic_after_preamble_is_not_truncated(self):
        self.row("topic", tags=["lasm", "lean", "formal-verification", "javascript"])
        prompt = "Before we start, I would really like you to help me understand what comes next and explain whether you think we could perhaps use Lasm Lean formal verification in JavaScript."
        self.assertEqual(self.hits(prompt), ["topic"])
        self.assertIn("javascript", xb.query_terms(prompt))

    def test_short_topic_ties_and_limits(self):
        self.row("b", tags=["paperqa2"])
        self.row("a", tags=["paperqa2"])
        self.assertEqual(self.hits("PaperQA2"), ["a"])
        with patch.object(xb, "HOOK_MAX", 5):
            self.assertEqual(self.hits("PaperQA2"), ["a", "b"])
        self.assertEqual(xb.search_text("PaperQA2", 0), "no matching bookmarks")
        self.assertEqual(xb.search_text("PaperQA2", -1), "no matching bookmarks")
        with patch.object(xb, "HOOK_MAX", 1):
            self.assertEqual(self.hits("PaperQA2"), ["a"])

    def test_cli_mcp_hook_agree_and_keep_log_contract(self):
        self.row("topic", tags=["blender", "remotion"], summary="Synthetic Blender Remotion example")
        before = xb.DB.read_bytes()
        query = "Blender Remotion"
        cli = self.run_cli("search", query)
        hook = self.run_cli("hook", stdin=json.dumps({"prompt": query}))
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "xb_search", "arguments": {"query": query}}}
        mcp = self.run_cli("mcp", stdin=json.dumps(request) + "\n")
        self.assertEqual(cli.stdout.strip(), json.loads(mcp.stdout)["result"]["content"][0]["text"])
        output = json.loads(hook.stdout)["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "UserPromptSubmit")
        self.assertIn(cli.stdout.strip(), output["additionalContext"])
        log = json.loads(xb.HOOK_LOG.read_text())
        self.assertEqual(set(log), {"at","s","ms","terms","passed","kept","weights","ids","hint_ids","recall","relative_trimmed","cap_trimmed","rerank","hints","fallback","unranked"})
        self.assertEqual(log["ids"], [xb.log_id("topic")])
        self.assertNotIn("Blender", json.dumps(log))
        self.assertEqual(xb.DB.read_bytes(), before)
        self.assertFalse(xb.VAULT.exists())
        with xb.db_ro() as con:
            with self.assertRaises(sqlite3.OperationalError):
                con.execute("DELETE FROM tweets")

    def test_hook_failures_are_silent_successes(self):
        for payload in ("{", "null", "[]", '{"prompt":7}', '{"prompt":["blender"]}'):
            result = self.run_cli("hook", stdin=payload)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        result = self.run_cli("hook", stdin=json.dumps({"prompt": "blender animation"}),
                              env={"XB_HOOK_RELATIVE": "invalid", "XB_HOOK_MAX": "invalid"})
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.con.close()
        xb.DB.write_bytes(b"broken database")
        result = self.run_cli("hook", stdin=json.dumps({"prompt": "blender animation"}))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        xb.DB.unlink()
        result = self.run_cli("hook", stdin=json.dumps({"prompt": "blender animation"}))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
