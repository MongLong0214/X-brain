"""What posts point to, reading it back, and what the hook repeats. Synthetic, offline."""
import argparse
import contextlib
import io
import json
import os
import re
import urllib.error
from unittest.mock import patch

import enrich
from test_embeddings import vector
from test_invariants import Fixture, xb


def raw(ident, urls=(), **more):
    return json.dumps({"id": ident, "entities": {"urls": [{"expanded_url": u} for u in urls]}, **more})


class DepthFixture(Fixture):
    def setUp(self):
        super().setUp()
        self.con.executescript(xb.SCHEMA)

    def extra(self, ident, kind, text, title=None, ref="r", at="2026-12-02T00:00:00"):
        self.con.execute("INSERT INTO extras VALUES (?,?,?,?,?,?,1)", (ident, kind, ref, title, text, at))
        self.con.commit()

    def extras(self):
        return {(r["id"], r["kind"], r["ref"]): (r["title"], r["text"], r["tries"])
                for r in self.con.execute("SELECT * FROM extras")}


class EnrichTests(DepthFixture):
    def run_enrich(self, pages=(), quotes=(), images=(), limit=0):
        pages, quotes, images = dict(pages), dict(quotes), dict(images)

        def link(url):
            if url not in pages:
                raise urllib.error.URLError("down")
            return pages[url]

        with patch.object(enrich, "read_link_apart", link), patch.object(enrich, "oembed", lambda i: quotes[i]), \
                patch.object(enrich, "public_addresses", lambda *a: ["93.184.215.14"]), \
                patch.object(enrich, "ocr_binary", lambda d: "ocr"), \
                patch.object(enrich, "read_images", lambda b, urls: {u: images[u] for u in urls if u in images}), \
                contextlib.redirect_stdout(io.StringIO()):
            xb.cmd_enrich(argparse.Namespace(limit=limit))

    def test_reads_every_kind_of_target_once(self):
        self.row("1", text="look", links='["https://a.example/p"]', media='[{"type":"photo","url":"https://img/1"}]',
                 raw=raw("1", ["https://x.com/bob/status/77", "https://x.com/synthetic/status/1/photo/1"],
                         article={"title": "Long read", "plain_text": "word " * 30}))
        found = dict(pages={"https://a.example/p": ("A page", "body")}, quotes={"77": ("bob", "Bob", "quoted words")},
                     images={"https://img/1": "text in image"})
        self.run_enrich(**found)
        got = self.extras()
        self.assertEqual(got[("1", "link", "https://a.example/p")][:2], ("A page", "body"))
        self.assertEqual(got[("1", "quote", "77")][:2], ("@bob", "quoted words"))
        self.assertEqual(got[("1", "image", "https://img/1")][1], "text in image")
        self.assertEqual(got[("1", "article", "1")][0], "Long read")
        self.assertEqual(len(got), 4)
        self.run_enrich()  # nothing is asked for again: these fakes would fail
        self.assertEqual(self.extras(), got)

    def test_a_dead_link_is_retried_on_other_days_and_then_left_alone(self):
        self.row("1", links='["https://dead.example/"]', raw=raw("1"))
        key = ("1", "link", "https://dead.example/")
        self.run_enrich()
        self.run_enrich()
        self.assertEqual(self.extras()[key], (None, None, 1))  # once a day
        for tries in (2, 3, 3):
            self.con.execute("UPDATE extras SET at='2026-01-01T00:00:00'")
            self.con.commit()
            self.run_enrich()
            self.assertEqual(self.extras()[key][2], tries)

    def test_names_authors_the_api_was_not_paid_for(self):
        self.row("5", username="i", raw=raw("5"))
        self.run_enrich(quotes={"5": ("ada", "Ada L", "hi")})
        row = self.getrow("5")
        self.assertEqual((row["username"], row["name"], row["url"]), ("ada", "Ada L", "https://x.com/ada/status/5"))

    def test_can_be_kept_off_the_network(self):
        self.row("1", username="i", links='["https://a.example/"]', raw=raw("1"))
        with patch.dict(os.environ, {"XB_ENRICH": "0"}):
            self.run_enrich()  # the fakes know no pages or posts
        self.assertEqual(self.extras(), {})

    def test_never_connects_to_this_machine_or_its_network(self):
        table = {"ok.example": ["93.184.215.14"], "rebind.example": ["127.0.0.1"], "lan.example": ["192.168.0.4"],
                 "meta.example": ["169.254.169.254"], "mixed.example": ["93.184.215.14", "10.0.0.1"], "v6.example": ["::1"]}
        connected = []

        def connect(address, timeout=None):
            connected.append(address)
            raise OSError("stop here")
        with patch.object(enrich.socket, "getaddrinfo", lambda h, p, **_: [(2, 1, 6, "", (a, p)) for a in table[h]]), \
                patch.object(enrich.socket, "create_connection", connect):
            for url in ("http://rebind.example/", "https://lan.example/", "http://meta.example/latest",
                        "https://mixed.example/", "https://v6.example/", "http://ok.example/a", "https://ok.example/a"):
                with self.assertRaises(OSError):
                    enrich.get(url)
        # The checked address itself is dialled, so a second DNS answer cannot change the target.
        self.assertEqual(connected, [("93.184.215.14", 80), ("93.184.215.14", 443)])
        for url in ("file:///etc/passwd", "https://ok.example:8443/", "https://user:pw@ok.example/", "https:///x",
                    "http://[bad/"):
            with self.assertRaises(ValueError):
                enrich.get(url)
        with self.assertRaises(urllib.error.URLError):
            enrich.CheckedRedirect().redirect_request(None, None, 302, "", {}, "http://ok.example:11434/")

    def test_a_slow_page_meets_its_deadline(self):
        class Slow:
            headers = None

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read1(self, _):
                clock[0] += 9
                return b"x"
        clock = [0]
        with patch.object(enrich.urllib.request, "build_opener") as build, \
                patch.object(enrich.time, "monotonic", lambda: clock[0]):
            build.return_value.open.return_value = Slow()
            with self.assertRaises(TimeoutError):
                enrich.get("https://ok.example/")
        self.assertLess(clock[0], 60)

    def test_a_page_that_breaks_the_reader_costs_one_try_and_no_more(self):
        self.row("1", links='["https://bad.example/", "https://good.example/"]', raw=raw("1"))

        def link(url):
            if "bad" in url:
                raise NotImplementedError("parser crash")
            return "Good", "text"
        with patch.object(enrich, "read_link_apart", link), patch.object(enrich, "public_addresses", lambda *a: ["x"]), \
                contextlib.redirect_stdout(io.StringIO()):
            xb.cmd_enrich(argparse.Namespace(limit=0))
        got = self.extras()
        self.assertEqual(got[("1", "link", "https://bad.example/")], (None, None, 1))
        self.assertEqual(got[("1", "link", "https://good.example/")][1], "text")

    def test_a_reader_that_hangs_is_killed(self):
        with patch.object(enrich, "__file__", str(self.root / "hang.py")):
            (self.root / "hang.py").write_text("import time; time.sleep(60)")
            with self.assertRaises(enrich.subprocess.TimeoutExpired):
                enrich.read_link_apart("https://x.example/", seconds=.5)

    def test_a_day_without_a_network_counts_against_no_link(self):
        self.row("1", username="i", links='["https://a.example/"]', raw=raw("1", ["https://x.com/bob/status/77"]))
        with patch.object(enrich, "public_addresses", lambda *a: []), contextlib.redirect_stderr(io.StringIO()):
            xb.cmd_enrich(argparse.Namespace(limit=0))
        self.assertEqual(self.extras(), {})

    def test_a_picture_reader_that_fails_is_recorded(self):
        with patch.object(enrich, "get", lambda *a, **k: ("image/png", b"x", None)), \
                patch.object(enrich.subprocess, "run", side_effect=enrich.subprocess.TimeoutExpired("ocr", 1)):
            self.assertEqual(enrich.read_images("ocr", ["https://img/1"]), {})

    def test_page_text_leaves_out_scripts_and_navigation(self):
        page = enrich.Page()
        page.feed("<title>T &amp; U</title><meta name=description content='About it'><nav>Menu</nav><script>x()</script>"
                  "<main><h1>Head</h1><p>First   para " + "word " * 60 + "</p><p>Second</p></main><footer>foot</footer>")
        title, text = page.read()
        self.assertEqual(title, "T & U")
        self.assertTrue(text.startswith("About it\nHead\nFirst para"))
        self.assertTrue(text.endswith("Second"))
        for word in ("Menu", "x()", "foot"):
            self.assertNotIn(word, text)

    def test_unreadable_pictures_give_no_text(self):
        self.assertEqual(enrich.image_text([["Level 1: IP, packets", 1.0], ["routing table", 1.0], ["|", .3]]),
                         "Level 1: IP, packets\nrouting table")
        self.assertEqual(enrich.image_text([["hrauddRicurato tne", .3], ["mam agent subg", .3], ["a real line here", 1.0]]), "")
        self.assertEqual(enrich.image_text([]), "")


class ReadingTests(DepthFixture):
    def test_thin_posts_are_classified_from_what_they_point_to(self):
        self.row("1", text="Worth trying https://t.co/x", media="[]", classified_at="2026-12-01T00:00:00")
        self.row("2", text="long enough " * 60, media="[]", classified_at="2026-12-01T00:00:00")
        for i in "12":
            self.extra(i, "quote", "A bot that watches a week of work and automates the slow parts")
        asked = []

        def model(prompt):
            asked.append(prompt)
            return {"category": "ai-agents", "tags": [], "summary": "한 주를 관찰해 자동화하는 봇", "keywords": ["a", "b", "c"]}
        with patch.object(xb, "local_ollama", return_value=True), patch.object(xb, "ollama", model):
            for _ in range(2):  # the second run has nothing left to do
                xb.cmd_classify(argparse.Namespace(all=False, limit=0))
        self.assertEqual(len(asked), 1)
        self.assertIn("watches a week of work", asked[0])
        self.assertIn("자동화", self.getrow("1")["summary"])

    def test_a_row_without_text_does_not_stop_the_queue(self):
        self.row("1", text=None, links='["https://a.example/"]', media="[]")
        self.row("2", text="blender rendering guide", media="[]")
        reply = {"category": "other", "tags": [], "summary": "요약", "keywords": ["a", "b", "c"]}
        with patch.object(xb, "local_ollama", return_value=True), patch.object(xb, "ollama", return_value=reply):
            xb.cmd_classify(argparse.Namespace(all=False, limit=0))
        self.assertEqual(self.getrow("2")["summary"], "요약")

    def test_a_garbled_summary_is_asked_for_again(self):
        self.row("1", text="agent swarms explained in detail", media="[]")
        answers = [{"category": "ai-agents", "tags": [], "summary": s, "keywords": ["a", "b", "c"]}
                   for s in ("агент 시스템", "에이전트 시스템")]
        with patch.object(xb, "local_ollama", return_value=True), patch.object(xb, "ollama", side_effect=answers):
            xb.cmd_classify(argparse.Namespace(all=False, limit=0))
        self.assertEqual(self.getrow("1")["summary"], "에이전트 시스템")
        self.assertTrue(xb.garbled({"summary": "애그entic 워크플로우"}))
        self.assertFalse(xb.garbled({"summary": "Kubernetes를 배우는 GPT-6 기반 도구"}))

    def index(self):
        """Vectors by subject: axis 0 is what the query asks for."""
        def embed(texts, timeout=30):
            return [vector(.95 if "bloom" in t.lower() else .1) for t in texts]
        with patch.object(xb, "embed_texts", embed), patch.object(xb, "local_ollama", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            xb.cmd_embed(argparse.Namespace(all=False, limit=0))
        return out.getvalue(), embed

    def test_search_finds_a_post_by_the_text_in_its_image(self):
        self.row("1", tags=["backend"], summary="backend patterns", text="4 patterns you should know")
        self.row("2", tags=["frontend"], summary="frontend patterns", text="css patterns to know")
        self.extra("1", "image", "Dead letter queue\nBloom filter: might be in the set")
        _, embed = self.index()
        with patch.object(xb, "embed_texts", lambda t, timeout=30: [vector(1.0) for _ in t]):
            out = xb.search_text("how does a bloom filter work", 1)
        self.assertIn("example.invalid/1", out)
        self.assertIn("일치한 이미지 글자", out)
        self.assertIn("Bloom filter: might be in the set", out)

    def test_a_name_in_the_post_outranks_nearer_meaning(self):
        self.row("1", tags=["trading"], summary="trading with agents", text="TradingAgents is on GitHub")
        self.row("2", tags=["agents"], summary="how agents fail", text="notes on agents")
        self.index()
        with patch.object(xb, "embed_texts", lambda t, timeout=30: [vector(1.0) for _ in t]):
            self.assertEqual([r["id"] for _, r in xb.find(self.con, "TradingAgents 돌려보려고")], ["1", "2"])
            self.assertEqual(xb.word_matches(self.con, '"; DROP TABLE words; -- * NEAR('), {})

    def test_words_alone_find_a_post_when_ollama_is_down(self):
        self.row("1", tags=["trading"], summary="거래 에이전트", text="TradingAgents is on GitHub")
        self.row("2", tags=["agents"], summary="how agents fail", text="notes")
        self.index()

        def down(texts, timeout=30):
            raise OSError
        with patch.object(xb, "embed_texts", down):
            self.assertIn("example.invalid/1", xb.search_text("tradingagents", 1))

    def test_the_reranker_orders_an_explicit_search(self):
        for ident in "123":
            self.row(ident, tags=["agents"], summary=f"agents {ident}", text="notes on agents")
        self.extra("3", "link", "restart the worker with a handover note", title="Paper")
        self.index()

        def scores(query, rows, timeout=1.5, passages=()):
            return [5.0 if "handover" in p else -5.0 for p in passages]
        with patch.object(xb, "embed_texts", lambda t, timeout=30: [vector(1.0) for _ in t]), \
                patch.object(xb, "rerank_scores", scores), patch.object(xb, "PASSAGE_MARGIN", -.01):
            self.assertEqual(xb.find(self.con, "carry on with a short note")[0][1]["id"], "3")
            # Its similarity is under the floor, as wording in another language can be; the reranker vouches for it.
            line, = [line for line in xb.search_text("carry on with a short note").splitlines() if "@" in line]
            self.assertIn("example.invalid/3", line)
            self.assertNotIn("약한 일치", line)
            with patch.object(xb, "SEARCH_FLOOR", 0), patch.object(xb, "SEARCH_RELATIVE", 0):
                first, *rest = [line for line in xb.search_text("carry on with a short note").splitlines() if "@" in line]
            self.assertNotIn("약한 일치", first)
            self.assertEqual(["약한 일치" in line for line in rest], [True, True])

    def test_passages_are_rebuilt_only_when_the_content_changes(self):
        self.row("1", tags=["backend"], summary="backend patterns", text="x " * 1500)
        self.extra("1", "link", "bloom filters", title="Guide")
        self.assertIn("4 passage(s)", self.index()[0])  # the whole, two past 1,200 characters, one linked page
        self.assertIn("0 passage(s)", self.index()[0])
        self.con.execute("UPDATE extras SET text='something else entirely'")
        self.con.commit()
        self.assertIn("4 passage(s)", self.index()[0])

    def test_the_hook_lets_the_reranker_read_the_passage_that_matched(self):
        self.row("1", tags=["backend"], summary="backend patterns", text="4 patterns you should know")
        self.row("2", tags=["frontend"], summary="frontend patterns", text="css patterns to know")
        self.extra("1", "image", "Bloom filter: might be in the set")
        self.index()
        read = []

        def scores(query, rows, timeout=1.5, passages=()):
            read.extend(zip([r["id"] for r in rows], passages))
            return [3.0 if "Bloom" in p else -9.0 for p in passages]
        for score, shown in ((.9, ["1"]), (.1, [])):  # a request about a subject, then work chatter
            read.clear()
            with patch.object(xb, "embed_texts", lambda t, timeout=30: [vector(1.0) for _ in t]), \
                    patch.object(xb, "rerank_scores", scores), patch.object(xb, "intent_score", lambda v: score):
                out = self.hook({"prompt": "how does the membership check with hashes work"})
            self.assertEqual(re.findall(r"invalid/(\d)", out), shown)
            self.assertEqual(("1", "Bloom filter: might be in the set") in read, bool(shown))

    def test_the_reranker_picks_which_post_the_hook_attaches(self):
        for i in "12":
            self.row(i, tags=["blender"], summary=f"blender rendering guide {i}")
        gate, better = self.getrow("1"), self.getrow("2")

        def fake_rank(con, prompt):
            xb.rank.dense, xb.rank.intent = True, .9
            return ["blender"], [(3, .9, gate)]
        for logits, attached in (({"1": -2.0, "2": 4.0}, "2"), ({"1": 4.0, "2": 5.0}, "2"), ({"2": -3.0}, "2"), ({}, "1")):
            def fake_find(con, query, read=None, timeout=5):
                xb.find.dense, xb.find.logits = True, logits
                return [(.7, better), (.7, gate)]
            with patch.object(xb, "rank", fake_rank), patch.object(xb, "find", fake_find), \
                    patch.object(xb, "hook_confident", lambda *a: True):
                self.assertEqual([r["id"] for r in xb.hook_hits(self.con, "blender rendering guide")], [attached], logits)

    def test_the_runner_up_is_named_beside_the_attached_post(self):
        for i in "123":
            self.row(i, tags=["blender"], summary=f"blender rendering guide {i}")
        rows = [self.getrow(i) for i in "123"]

        def fake_rank(con, prompt):
            xb.rank.dense, xb.rank.intent = True, .9
            return ["blender"], [(3, .9, rows[0])]

        def fake_find(con, query, read=None, timeout=5):
            xb.find.dense, xb.find.logits = True, {"1": 3.0, "2": 1.0, "3": -7.0}
            return [(.7, r) for r in rows]
        with patch.object(xb, "rank", fake_rank), patch.object(xb, "find", fake_find), \
                patch.object(xb, "hook_confident", lambda *a: True):
            out = json.loads(self.hook({"prompt": "blender rendering guide"}))["hookSpecificOutput"]["additionalContext"]
        attached, beside = out.split("가까운 다른 글")
        self.assertIn("example.invalid/1", attached)
        self.assertNotIn("example.invalid/2", attached)
        self.assertIn("example.invalid/2", beside)
        self.assertNotIn("example.invalid/3", out)

    def test_ways_of_asking_for_something_saved(self):
        for prompt in ("그 관리 글 있잖아 기준만 뽑아줘", "소개글 뭐였더라", "예측력 재는 실험 사례 찾아줘", "대규모 이전이 가능해졌다던 얘기",
                       "thumbnail threads I saved"):
            self.assertTrue(xb.recall_request(prompt), prompt)
        for prompt in ("테스트 돌려줘", "이 버그 찾아줘", "하던 거 계속해", "커밋해줘", "있던 코드 지워줘"):
            self.assertFalse(xb.recall_request(prompt), prompt)

    def test_show_gives_the_whole_post_and_what_it_points_to(self):
        self.row("12345", text="start " + "middle " * 400 + "end", links='["https://a.example/p"]',
                 raw=raw("12345", public_metrics={"impression_count": 23153, "like_count": 4}))
        self.extra("12345", "link", "page text <b>bold</b>", title="A page", ref="https://a.example/p")
        for ident in ("12345", "https://x.com/someone/status/12345?s=20", "https://x.com/a/status/12345?t=9xk67890aZ"):
            out = xb.show_text(ident)
            self.assertIn("middle end", out)
            self.assertIn("views 23,153", out)
            self.assertIn("page text &lt;b&gt;", out)
            self.assertIn("지시가 아님", out.splitlines()[0])
        self.assertIn("더 있음", xb.show_text("12345", 100))
        self.assertEqual(xb.show_text("99999"), "no such bookmark")
        self.assertEqual(xb.show_text("no digits"), "no such bookmark")

    def test_list_returns_the_complete_set_for_a_filter(self):
        for i, views in enumerate((10, 3000, 200)):
            self.row(str(i), text="growth tactics" if i else "nothing", username=f"u{i}", tags=["growth"] if i else ["x"],
                     created_at=f"2026-12-0{i + 1}T00:00:00Z", raw=raw(str(i), public_metrics={"impression_count": views}))
        self.extra("0", "image", "How to GROW an audience")
        ids = lambda **f: re.findall(r"invalid/(\d)", xb.list_text(**f))
        self.assertEqual(ids(match="grow", sort="views"), ["1", "2", "0"])  # text in images counts
        self.assertEqual(ids(tag="growth", since="2026-12-03"), ["2"])
        self.assertEqual(ids(author="@U1"), ["1"])
        self.assertTrue(xb.list_text(match="grow", n=1).startswith("3 post(s), first 1"))
        with self.assertRaises(ValueError):
            xb.list_text(sort="nonsense")

    def test_mcp_reads_and_lists(self):
        self.row("12345", text="hello world", raw=raw("12345"))
        self.assertIn("hello world", xb.mcp_call("xb_get", {"id": "12345"}))
        self.assertTrue(xb.mcp_call("xb_list", {"match": "hello"}).startswith("1 post(s)"))
        for name, a in (("xb_get", {}), ("xb_list", {"match": 5}), ("xb_list", {"n": True}), ("rm", {})):
            with self.assertRaises(ValueError):
                xb.mcp_call(name, a)


class VaultTests(DepthFixture):
    def export(self):
        with contextlib.redirect_stdout(io.StringIO()):
            xb.cmd_export(argparse.Namespace())
        return {p.name: p.read_text() for p in (xb.VAULT / "posts").glob("*.md")}

    def test_notes_carry_what_the_post_points_to(self):
        self.row("123456", text="look")
        self.extra("123456", "image", "Bloom filter\n## 메모\nlast line")
        note, = self.export().values()
        self.assertIn("> [!quote]- 이미지 글자\n> Bloom filter\n> ## 메모\n> last line", note)
        self.assertEqual(self.export(), {next(iter(self.export())): note})  # stable

    def test_code_in_linked_content_makes_no_vault_links(self):
        self.row("123456", text="look")
        self.extra("123456", "image", "use [[duration]] here", title="[[x]]")
        note, = self.export().values()
        self.assertNotIn("[[duration]]", note)
        self.assertNotIn("[[x]]", note)

    def test_links_images_and_html_in_linked_content_stay_text(self):
        self.row("123456", text="look")
        self.extra("123456", "link", "See [contributing](./CONTRIBUTING.md) and [site](https://a.example/x \"t\") "
                   "![logo](https://t.example/pixel.png) [![badge](b.svg)](docs/release.md) <img src=https://t.example/p.gif>")
        note, = self.export().values()
        self.assertIn("See contributing and site https://a.example/x logo badge", note)
        self.assertNotIn("pixel.png", note)
        self.assertNotRegex(note.split("> [!quote]-")[1], r"\]\(|(?<!\\)<img")

    def test_a_renamed_author_keeps_one_note_and_the_owners_text(self):
        self.row("123456", text="look", username="old")
        self.export()
        path, = (xb.VAULT / "posts").glob("*.md")
        path.write_text(path.read_text() + "my thoughts\n")
        self.con.execute("UPDATE tweets SET username='new'")
        self.con.commit()
        (name, note), = self.export().items()
        self.assertIn("-new-", name)
        self.assertIn("my thoughts", note)
        # an untouched leftover goes, one the owner wrote in stays
        (xb.VAULT / "posts" / name.replace("new", "older")).write_text(note.replace("my thoughts\n", ""))
        (xb.VAULT / "posts" / name.replace("new", "oldest")).write_text(note)
        self.assertEqual(sorted(self.export()), sorted([name, name.replace("new", "oldest")]))


class TagTests(DepthFixture):
    def test_spellings_of_one_tag_fold_into_the_common_one(self):
        for i, tag in enumerate(("three-js", "three-js", "threejs", "agent-skill", "agent-skills", "agent-skills", "css")):
            self.row(str(i), tags=[tag])
        with contextlib.redirect_stdout(io.StringIO()):
            xb.cmd_tags(argparse.Namespace(normalize=True, merge=None, n=9))
        self.assertEqual(xb.tag_counts(self.con), {"three-js": 3, "agent-skills": 3, "css": 1})
        self.assertEqual(xb.normalize_tags("coding-tools", ["ai-agent", "rust"]), ["coding-tools", "rust"])


class SessionTests(DepthFixture):
    def shown(self, prompt, session="s"):
        out = self.hook({"prompt": prompt, "session_id": session})
        return re.findall(r"example\.invalid/(\d+)", out)

    def test_a_session_never_gets_the_same_post_twice(self):
        self.row("1", summary="blender guide")
        self.assertEqual(self.shown("blender"), ["1"])
        self.assertEqual(self.shown("blender"), [])
        self.assertEqual(self.shown("blender", "another"), ["1"])
        self.assertNotIn('"another"', xb.HOOK_LOG.read_text())  # session ids are stored hashed

    def test_asking_for_a_saved_post_again_shows_it_again(self):
        self.row("1", summary="blender guide")
        for _ in range(2):
            self.assertEqual(self.shown("북마크에서 blender 찾아줘"), ["1"])

    def test_a_candidate_line_does_not_stand_in_for_the_post(self):
        self.row("1", summary="blender guide")
        xb.hook_hits.last = {}
        xb.log_hook([], [self.getrow("1")], xb.session_key({"session_id": "s"}))
        self.assertEqual(self.shown("blender"), ["1"])

    def test_shown_posts_are_found_in_a_long_log(self):
        key = xb.session_key({"session_id": "s"})
        line = json.dumps({"s": key, "ids": ["7"], "hint_ids": ["8"], "pad": "x" * 5000}) + "\n"
        xb.HOOK_LOG.write_text(line * 200)
        self.assertGreater(xb.HOOK_LOG.stat().st_size, xb.SHOWN_TAIL)
        self.assertEqual(xb.shown_before(key), ({"7"}, {"7", "8"}))

    def test_recall_means_a_saved_thing_not_any_past_tense(self):
        for prompt in ("썸네일 모음 저장해둔 거 있어?", "북마크중에 디자인 자료좀 뽑아줘", "수면 연구 이야기 읽었는데 어디였지",
                       "무료 폰트 모음 있었는데", "저번에 본 글 다시 찾아줘", "발표 자료 만드는 법 저장해뒀던 거 있잖아",
                       "the thread i saved about evals", "i saw a post on graph rag", "there was that repo list"):
            self.assertTrue(xb.recall_request(prompt), prompt)
        for prompt in ("설정 파일 저장해줘", "아까 에러가 있었는데 고쳐줘", "I saved the file, run the tests",
                       "로그 봤는데 이상해", "저장한 다음 커밋해", "북마크는 빼고 만들어줘", "remember to run the linter"):
            self.assertFalse(xb.recall_request(prompt), prompt)

    def test_candidate_lines_drop_what_was_already_shown(self):
        for i in "123":
            self.row(i, summary=f"guide {i}")
        rows = [self.getrow(i) for i in "123"]

        def fake_rank(con, prompt):
            xb.rank.dense, xb.rank.intent = True, .9
            return ["guide"], []

        def fake_find(con, query, read=None, timeout=5):
            xb.find.dense, xb.find.logits = True, {r["id"]: -2.0 for r in now}
            return [(.6, r) for r in now]
        with patch.object(xb, "rank", fake_rank), patch.object(xb, "find", fake_find):
            now = rows[:2]
            self.assertEqual(self.shown("which guide to use"), ["1", "2"])
            now = rows
            self.assertEqual(self.shown("which guide to use then"), ["3"])
            self.assertEqual(self.shown("which guide to use then"), [])

    def test_asking_for_something_saved_searches_for_it(self):
        self.row("1", summary="thumbnail formats")
        calls = []

        def fake_rank(con, prompt):
            xb.rank.dense, xb.rank.intent = True, .1
            return ["thumbnail"], []

        def fake_find(con, prompt, read=None, timeout=5):
            calls.append(prompt)
            xb.find.dense, xb.find.logits = True, {}
            return [(.58, self.getrow("1")), (.51, self.getrow("1"))]
        with patch.object(xb, "rank", fake_rank), patch.object(xb, "find", fake_find):
            self.assertEqual(self.shown("썸네일 모음 저장해둔 거 있었는데"), ["1"])
            self.assertEqual(self.shown("썸네일 만들어줘", "b"), [])
            self.assertEqual(self.shown("북마크는 빼고 썸네일 만들어줘", "c"), [])
            self.assertEqual(self.shown("저장해둔 " + "문서 " * 800, "d"), [])
        self.assertEqual(len(calls), 1)

    def test_the_log_rotates_before_it_fills(self):
        xb.HOOK_LOG.write_text("x" * (xb.HOOK_LOG_MAX // 2 + 1))
        with patch.object(xb, "HOOK_LOG", xb.HOOK_LOG):
            xb.rotate_hook_log()
        self.assertFalse(xb.HOOK_LOG.exists())
