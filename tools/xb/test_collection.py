"""Collection: what a run reads, what it costs and what it leaves for the next one. Synthetic, offline."""
import argparse
import contextlib
import io
import json
import os
import sqlite3
import sys
import subprocess
import datetime as dt
from pathlib import Path
from unittest.mock import patch

from test_invariants import Fixture, xb


class FakeX:
    """The owner's bookmarks, newest-saved first, behind the real api_get and its spend guard."""

    def __init__(self, ids):
        self.ids, self.reads, self.fail_at, self.reject = list(ids), 0, None, set()

    def http(self, method, url, headers=None, data=None):
        query = dict(xb.urllib.parse.parse_qsl(xb.urllib.parse.urlsplit(url).query))
        if url.split("?")[0].endswith("/users/me"):
            return 200, {}, {"data": {"id": "9"}}
        self.query = query
        token = query.get("pagination_token")
        if token in self.reject:
            return 400, {}, {"error": "invalid pagination_token"}
        start = int(token or 0)
        if self.fail_at is not None and start >= self.fail_at:
            return 402, {}, {"error": "credits depleted"}
        got = self.ids[start:start + int(query["max_results"])]
        self.reads += len(got)
        end = start + len(got)
        meta = {"next_token": str(end)} if end < len(self.ids) else {}
        return 200, {}, {"data": [{"id": i, "author_id": "a" + i, "text": "post " + i} for i in got], "meta": meta}


class CollectionTests(Fixture):
    def setUp(self):
        super().setUp()
        self.clock = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
        for name, value in {"refresh_token": lambda: "t", "MONTH_CAP": 5.0, "DAY_CAP": 1.0}.items():
            p = patch.object(xb, name, value)
            p.start()
            self.addCleanup(p.stop)

    def store(self, ids, day):
        for i in ids:
            self.row(i, first_seen=f"2026-11-{day:02d}T00:00:00+00:00")

    def run_fetch(self, x, full=False):
        x.reads, err = 0, io.StringIO()
        with patch.object(xb, "http", x.http), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            xb.cmd_fetch(argparse.Namespace(full=full))
        return err.getvalue()

    def stored(self):
        return {r[0] for r in self.con.execute("SELECT id FROM tweets")}

    def state(self):
        return json.loads((xb.DATA / "fetch_state.json").read_text())

    def test_a_normal_run_stops_once_it_reaches_what_is_stored(self):
        self.store([str(i) for i in range(100, 60, -1)], 1)
        x = FakeX([str(i) for i in range(103, 60, -1)])
        self.run_fetch(x)
        self.assertEqual(x.reads, 10)  # three new posts, one page
        self.assertLessEqual({"103", "102", "101"}, self.stored())
        self.assertNotIn("resume", self.state())

    def test_reads_never_ask_for_billed_user_objects(self):
        x = FakeX(["1"])
        self.run_fetch(x)
        self.assertEqual(x.query["expansions"], "attachments.media_keys")
        self.assertNotIn("user.fields", x.query)
        month, _ = xb._spend()
        self.assertAlmostEqual(month, xb.PRICE_USER + xb.PRICE_BOOKMARK)  # own id once, then one bookmark
        self.run_fetch(x)
        self.assertAlmostEqual(xb._spend()[0], xb.PRICE_USER + 2 * xb.PRICE_BOOKMARK)

    def test_a_capped_run_loses_nothing(self):
        self.store([str(i) for i in range(100, 60, -1)], 1)
        everything = [str(i) for i in range(160, 60, -1)]
        x = FakeX(everything)
        (xb.DATA / "me_id").write_text("9")
        with patch.object(xb, "DAY_CAP", .025):
            self.assertIn("the next run continues", self.run_fetch(x))
        self.assertEqual(self.state()["resume"], "20")
        # Two more posts were saved in the meantime. The next run reads them, then goes back.
        x = FakeX(["162", "161"] + everything)
        self.run_fetch(x)
        self.assertEqual(self.stored(), set(everything) | {"161", "162"})
        self.assertNotIn("resume", self.state())
        self.run_fetch(x)
        self.assertEqual(x.reads, 10)

    def test_a_network_failure_midway_loses_nothing(self):
        x = FakeX([str(i) for i in range(50, 0, -1)])
        x.fail_at = 20
        self.run_fetch(x)
        x.fail_at = None
        self.run_fetch(x)
        self.assertEqual(self.stored(), {str(i) for i in range(1, 51)})

    def test_a_killed_first_run_loses_nothing(self):
        x = FakeX([str(i) for i in range(100, 0, -1)])

        class Killed(BaseException):
            pass
        real, calls = x.http, []

        def http(*a, **k):
            calls.append(1)
            if len(calls) == 4:  # own id, then two pages, then the power goes
                raise Killed
            return real(*a, **k)
        # Neither `finally` nor any handler runs when a process is killed.
        source = xb.cmd_fetch.__wrapped__
        with patch.object(xb, "http", http), patch.object(xb, "write_whole", self.first_write_only()), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(Killed):
            source(self.con, argparse.Namespace(full=False))
        self.assertEqual(len(self.stored()), 20)
        self.run_fetch(x)
        self.assertEqual(len(self.stored()), 100)

    def first_write_only(self):
        """The state as a kill would leave it: what was written before the first page was stored."""
        real, done = xb.write_whole, []

        def write(path, text):
            if path.name != "fetch_state.json" or not done:
                real(path, text)
            if path.name == "fetch_state.json":
                done.append(1)
        return write

    def test_an_expired_position_falls_back_to_walking_down(self):
        self.store([str(i) for i in range(100, 60, -1)], 1)
        everything = [str(i) for i in range(160, 60, -1)]
        x = FakeX(everything)
        (xb.DATA / "me_id").write_text("9")
        with patch.object(xb, "DAY_CAP", .025):
            self.run_fetch(x)
        x.reject = {"20"}
        x.ids = ["161"] + everything
        self.run_fetch(x)
        self.assertEqual(self.stored(), set(everything) | {"161"})

    def test_gaps_left_by_older_versions_are_closed(self):
        self.store([str(i) for i in range(50, 30, -1)], 1)            # complete up to here
        self.store([str(i) for i in range(100, 90, -1)], 5)           # a capped run's newest ten
        self.store([str(i) for i in range(130, 120, -1)], 6)          # and the next day's
        (xb.DATA / "fetch_state.json").write_text(json.dumps({"complete_until": "2026-11-02T00:00:00+00:00"}))
        self.run_fetch(FakeX([str(i) for i in range(131, 30, -1)]))
        self.assertEqual(self.stored(), {str(i) for i in range(31, 132)})

    def test_a_page_of_deleted_posts_is_not_the_end(self):
        x = FakeX([str(i) for i in range(30, 0, -1)])
        real = x.http

        def http(method, url, headers=None, data=None):
            status, h, body = real(method, url, headers, data)
            if "pagination_token=10" in url:
                body = {"meta": body["meta"]}
            return status, h, body
        x.http = http
        self.run_fetch(x)
        self.assertEqual(self.stored(), {str(i) for i in (*range(1, 11), *range(21, 31))})

    def test_an_old_post_saved_again_does_not_end_the_walk(self):
        self.store([str(i) for i in range(50, 0, -1)], 1)
        x = FakeX(["7"] + [str(i) for i in range(75, 0, -1) if i != 7])
        self.run_fetch(x)
        self.assertEqual(self.stored(), {str(i) for i in range(1, 76)})

    def test_a_failed_first_request_changes_nothing(self):
        self.store(["5"], 1)
        x = FakeX(["6", "5"])
        x.fail_at = 0
        with self.assertRaises(SystemExit):
            self.run_fetch(x)
        self.assertFalse((xb.DATA / "fetch_state.json").exists())
        self.assertEqual(self.con.execute("SELECT count(*) FROM runs").fetchone()[0], 0)

    def test_the_spend_caps_stop_a_request_before_it_is_sent(self):
        x = FakeX([str(i) for i in range(40)])
        for cap in ("MONTH_CAP", "DAY_CAP"):
            with self.subTest(cap), patch.object(xb, cap, .005), self.assertRaises(xb.BudgetReached):
                self.run_fetch(x)
            self.assertEqual(x.reads, 0)

    def test_only_the_scheduled_job_may_read_when_told_so(self):
        x = FakeX(["1"])
        with patch.dict(os.environ, {"XB_SCHEDULED_ONLY": "1"}):
            with self.assertRaises(SystemExit), patch.object(xb, "refresh_token") as rotated:
                self.run_fetch(x)
            rotated.assert_not_called()
            with patch.dict(os.environ, {"XB_SCHEDULED": "1"}):
                self.run_fetch(x)
        self.assertEqual(self.stored(), {"1"})

    def test_known_authors_survive_pages_without_user_objects(self):
        self.row("1", author_id="77", username="ada", name="Ada", first_seen="2026-11-01T00:00:00+00:00")
        xb.upsert_page(self.con, {"data": [{"id": "1", "author_id": "77", "text": "again"},
                                           {"id": "2", "author_id": "77", "text": "another"},
                                           {"id": "3", "author_id": "88", "text": "stranger"}]})
        self.assertEqual([self.getrow(i)["username"] for i in "123"], ["ada", "ada", "i"])
        self.assertEqual(self.getrow("2")["url"], "https://x.com/ada/status/2")
        self.assertEqual(self.getrow("3")["url"], "https://x.com/i/status/3")  # still opens the post

    def test_one_failing_step_does_not_stop_the_daily_run(self):
        ran = []

        def spent(_):
            raise xb.BudgetReached("cap")

        steps = {n: (lambda _, n=n: ran.append(n)) for n in
                 ("cmd_classify", "cmd_embed", "cmd_export", "cmd_backup", "cmd_hook_review")}
        with contextlib.ExitStack() as stack:
            for name, fake in {**steps, "cmd_fetch": spent, "vault_check": lambda: []}.items():
                stack.enter_context(patch.object(xb, name, fake))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            err = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            with self.assertRaises(SystemExit) as stop:
                xb.cmd_daily(None)
        self.assertEqual(ran, list(steps))
        self.assertIn("fetch", str(stop.exception))  # and the scheduler still sees the failure
        self.assertIn("cap", err.getvalue())

    def test_backup_is_a_usable_copy_and_old_ones_go(self):
        self.row("1", text="keep me")
        folder = xb.DATA / "backups"
        folder.mkdir()
        for day in range(1, 8):
            (folder / f"xb-2026-01-0{day}.sqlite").write_text("old")
        with contextlib.redirect_stdout(io.StringIO()):
            xb.cmd_backup(None)
        kept = sorted(p.name for p in folder.iterdir())
        self.assertEqual(len(kept), xb.BACKUPS)
        copy = sqlite3.connect(folder / kept[-1])
        self.addCleanup(copy.close)
        self.assertEqual(copy.execute("SELECT text FROM tweets").fetchone()[0], "keep me")

    def test_a_shrunken_database_never_replaces_good_backups(self):
        for i in range(20):
            self.row(str(i), text="post")
        with contextlib.redirect_stdout(io.StringIO()):
            xb.cmd_backup(None)
            (xb.DATA / "backups").joinpath(f"xb-{dt.date.today()}.sqlite").rename(xb.DATA / "backups" / "xb-2026-01-01.sqlite")
            self.con.execute("DELETE FROM tweets WHERE id<>'1'")
            self.con.commit()
            for _ in range(3):
                with self.assertRaises(OSError):
                    xb.cmd_backup(None)
        kept = list((xb.DATA / "backups").glob("xb-*.sqlite"))
        self.assertEqual([xb.count_posts(p) for p in kept], [20])

    def test_search_says_when_collection_has_stopped(self):
        self.row("1", tags=["blender"], summary="blender rendering", text="blender rendering tips")
        at = dt.datetime.now() - dt.timedelta(days=3, hours=1)
        self.con.execute("INSERT INTO runs VALUES (?,1,1,'pages=1')", (at.isoformat(timespec="seconds"),))
        self.con.commit()
        self.assertIn("3일째", xb.search_text("blender rendering"))
        self.con.execute("INSERT INTO runs VALUES (?,1,0,'pages=1')",
                         (dt.datetime.now().isoformat(timespec="seconds"),))
        self.con.commit()
        self.assertNotIn("일째", xb.search_text("blender rendering"))

    def test_settings_file_applies_and_the_environment_wins(self):
        config = self.root / "config.json"
        config.write_text(json.dumps({"XB_DATA": str(self.root / "from-file"), "XB_VAULT": "~/v", "OTHER": "x"}))
        code = "import xb, os; print(xb.DATA); print(xb.VAULT); print('OTHER' in os.environ)"
        env = {k: v for k, v in os.environ.items() if not k.startswith("XB_")}

        def run(**extra):
            return subprocess.run([sys.executable, "-B", "-c", code], cwd=Path(xb.__file__).parent, text=True,
                                  capture_output=True, env={**env, "XB_CONFIG": str(config), **extra})
        self.assertEqual(run().stdout.split(), [str(self.root / "from-file"), str(Path.home() / "v"), "False"])
        self.assertIn("/elsewhere", run(XB_DATA="/elsewhere").stdout)
        config.write_text(json.dumps({"XB_SCHEDULED_ONLY": True, "XB_ENRICH": False}))
        switches = subprocess.run([sys.executable, "-B", "-c", "import xb, os; print(os.environ['XB_SCHEDULED_ONLY'],"
                                   " os.environ['XB_ENRICH'])"], cwd=Path(xb.__file__).parent, text=True,
                                  capture_output=True, env={**env, "XB_CONFIG": str(config)})
        self.assertEqual(switches.stdout.split(), ["1", "0"])
        config.write_text("{broken")
        broken = run()
        self.assertNotEqual(broken.returncode, 0)  # never fall back to an empty default database
        self.assertIn("not a JSON object", broken.stderr)
