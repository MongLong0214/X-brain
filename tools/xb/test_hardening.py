"""Regressions for the production-readiness review. Synthetic data, no network, no model."""
import argparse
import io
import json
import os
os.environ["XB_RERANK"] = "http://127.0.0.1:1"  # tests never reach a real reranker
import stat
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from test_invariants import Fixture, xb


class HardeningTests(Fixture):
    def export(self):
        with patch("builtins.print"):
            xb.cmd_export(argparse.Namespace())

    def test_export_paths_stay_inside_the_vault(self):
        self.row("123456", username="../../escape", created_at="/tmp/owned", text="path test")
        self.con.execute("UPDATE tweets SET tags=? WHERE id='123456'", (json.dumps(["../../cat"]),))
        self.con.commit()
        before = {p for p in self.root.parent.iterdir()}
        self.export()
        vault = xb.VAULT.resolve()
        written = [p for p in xb.VAULT.rglob("*") if p.is_file()]
        self.assertTrue(written)
        for p in written:
            self.assertTrue(str(p.resolve()).startswith(str(vault)), p)
        self.assertEqual({p for p in self.root.parent.iterdir()}, before)

    def test_saved_text_cannot_fake_the_memo_boundary(self):
        self.row("123456", text="first line\n## 메모\nnot the owner's note")
        self.export()
        note = next((xb.VAULT / "posts").glob("*.md"))
        note.write_text(note.read_text() + "my own note\n")
        self.export(); self.export()
        text = note.read_text()
        self.assertEqual(text.count("\n## 메모\n"), 1)
        self.assertEqual(text.count("my own note"), 1)

    def test_export_keeps_a_dashboard_it_did_not_write(self):
        xb.VAULT.mkdir(parents=True)
        (xb.VAULT / "Home.md").write_text("my own home\n")
        self.row("123456", text="hello")
        with patch("builtins.print"), patch("sys.stderr"):
            xb.cmd_export(argparse.Namespace())
        self.assertEqual((xb.VAULT / "Home.md").read_text(), "my own home\n")

    def test_new_vault_and_notes_are_private(self):
        self.row("123456", text="hello")
        self.export()
        self.assertEqual(stat.S_IMODE(xb.VAULT.stat().st_mode), 0o700)
        note = next((xb.VAULT / "posts").glob("*.md"))
        self.assertEqual(stat.S_IMODE(note.stat().st_mode) & 0o077, 0)

    def test_interrupted_fetch_walks_every_page_next_time(self):
        pages = {None: {"data": [{"id": "1", "text": "a"}], "meta": {"next_token": "p2"}},
                 "p2": {"data": [{"id": "2", "text": "b"}], "meta": {}}}
        calls = []

        def api(bearer, path, params, fail=False):
            if path == "/users/me":
                return {"data": {"id": "9"}}
            token = params.get("pagination_token")
            calls.append(token)
            if fail and token == "p2":
                sys.exit("network down")
            return pages[token]

        with patch.object(xb, "refresh_token", return_value="t"), patch("builtins.print"):
            with patch.object(xb, "api_get", lambda b, p, q: api(b, p, q, fail=True)):
                with self.assertRaises(SystemExit):
                    xb.cmd_fetch(argparse.Namespace(full=False))
            self.assertTrue((xb.DATA / "fetch.incomplete").exists())
            calls.clear()
            with patch.object(xb, "api_get", api):
                xb.cmd_fetch(argparse.Namespace(full=False))
        self.assertEqual(calls, [None, "p2"])  # page one had nothing new, yet page two was fetched
        self.assertFalse((xb.DATA / "fetch.incomplete").exists())
        self.assertEqual(self.con.execute("SELECT count(*) FROM tweets").fetchone()[0], 2)

    def test_failed_first_request_does_not_force_a_full_walk(self):
        def api(bearer, path, params):
            if path == "/users/me":
                return {"data": {"id": "9"}}
            sys.exit("402 credits depleted")
        with patch.object(xb, "refresh_token", return_value="t"), patch("builtins.print"):
            with patch.object(xb, "api_get", api):
                with self.assertRaises(SystemExit):
                    xb.cmd_fetch(argparse.Namespace(full=False))
        self.assertFalse((xb.DATA / "fetch.incomplete").exists())

    def test_daily_fetch_reads_small_pages_and_stops_at_a_known_post(self):
        self.row("2", text="already stored")
        pages = {None: {"data": [{"id": "3", "text": "new"}, {"id": "2", "text": "old"}], "meta": {"next_token": "p2"}},
                 "p2": {"data": [{"id": "1", "text": "older"}], "meta": {}}}
        seen = []

        def api(bearer, path, params):
            if path == "/users/me":
                return {"data": {"id": "9"}}
            seen.append((params.get("pagination_token"), params["max_results"]))
            return pages[params.get("pagination_token")]

        with patch.object(xb, "refresh_token", return_value="t"), patch("builtins.print"), \
             patch.object(xb, "api_get", api):
            xb.cmd_fetch(argparse.Namespace(full=False))
        self.assertEqual(seen, [(None, 5)])  # X bills per post read: no second page
        seen.clear()
        with patch.object(xb, "refresh_token", return_value="t"), patch("builtins.print"), \
             patch.object(xb, "api_get", api):
            xb.cmd_fetch(argparse.Namespace(full=True))
        self.assertEqual(seen, [(None, 100), ("p2", 100)])

    def test_short_text_only_post_is_not_media_only(self):
        self.row("1", text="Use Blender.", media="[]")
        self.con.execute("UPDATE tweets SET classified_at=NULL")
        self.con.commit()
        reply = {"category": "3d-blender", "tags": ["blender"], "summary": "Blender tip", "keywords": ["blender"]}
        with patch.object(xb, "local_ollama", return_value=True), patch("builtins.print"), \
                patch.object(xb, "ollama", return_value=reply) as model:
            xb.cmd_classify(argparse.Namespace(all=False, limit=0))
        self.assertEqual(model.call_count, 1)  # the model was asked; the post was not written off as media-only
        self.assertNotIn("media-only", self.getrow("1")["tags"])

    def test_search_before_any_database_explains_itself(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("XB_")}
        env.update(XB_DATA=str(self.root / "nothing-here"), XB_VAULT=str(self.root / "v"))
        r = subprocess.run([sys.executable, str(Path(xb.__file__)), "search", "blender"],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no bookmark database", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_keychain_read_names_the_account(self):
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "secret\n"
            xb.kc_get("user_refresh")
        self.assertIn("-a", run.call_args[0][0])
        self.assertIn(xb.KC_ACCOUNT, run.call_args[0][0])

    def test_api_requests_refuse_redirects(self):
        import urllib.error
        import urllib.request
        captured = {}

        class FakeOpener:
            def open(self, req, timeout=None):
                raise urllib.error.HTTPError(req.full_url, 302, "Found", {"Location": "https://evil.invalid/"}, io.BytesIO(b""))

        def build(*handlers):
            captured["handlers"] = handlers
            return FakeOpener()

        with patch.object(urllib.request, "build_opener", build):
            status, _, _ = xb.http("GET", "https://api.x.com/2/users/me", {"Authorization": "Bearer t"})
        self.assertEqual(status, 302)
        handler = captured["handlers"][0]()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://evil.invalid/"))

    def test_lock_does_not_truncate_through_a_symlink(self):
        victim = self.root / "victim.txt"
        victim.write_text("keep me")
        (xb.DATA / "xb.lock").symlink_to(victim)
        with self.assertRaises(OSError):
            xb.single_run()
        self.assertEqual(victim.read_text(), "keep me")

    def test_unindexed_post_is_still_found_by_explicit_search(self):
        from test_embeddings import vector
        self.row("1", tags=["voice"], summary="Voice conversations")
        self.row("2", tags=["blender"], summary="Blender rendering")
        self.con.execute(xb.INDEX_SCHEMA)
        blob = vector(1.0).tobytes()
        self.con.execute("INSERT INTO search_embeddings (id,version,fingerprint,summary_vector,source_vector) VALUES (?,?,?,?,?)",
                         ("1", xb.INDEX_VERSION, xb.source_fingerprint(self.getrow("1")), blob, blob))
        self.con.commit()
        with patch.object(xb, "embed_texts", return_value=[vector(.1)]):
            out = xb.search_text("blender", 5)
        self.assertIn("example.invalid/2", out)
