"""Read what a saved post points to: the quoted post, linked pages, X articles and text inside images.

Many saved posts are one line above the thing that was worth saving. Everything found here is stored
in the local `extras` table; classification, search and `xb show` read it from there. Only public
addresses taken from the posts are requested, without cookies or credentials, and images are read by
the macOS Vision framework on this machine. XB_ENRICH=0 turns the network part off.
"""
import datetime as dt
import html
import http.client
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path

TEXT_MAX = 20000       # characters kept per item
BYTES_MAX = 3_000_000  # and read per page
IMAGES_MAX = 10
TRIES = 3              # a dead link is asked again on later days, not forever
AGENT = "Mozilla/5.0 (compatible; xb-bookmark-reader)"
STATUS = re.compile(r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/[^/]+/status/(\d+)(/(?:photo|video)/)?")


# ---------- network ----------

def public_addresses(host, port):
    """The addresses of a host, or nothing if any of them is not public."""
    try:
        found = [info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
        return found if all(ipaddress.ip_address(a.split("%")[0]).is_global for a in found) else []
    except (OSError, ValueError, UnicodeError):
        return []


def allowed(url):
    """Saved posts are written by strangers: only plain web addresses, never a port or login of their choice."""
    try:
        parts = urllib.parse.urlsplit(url)
        return (parts.scheme in ("http", "https") and bool(parts.hostname) and not parts.username
                and not parts.password and parts.port in (None, 80, 443))
    except ValueError:
        return False


def connect_public(address, timeout=None, source_address=None):
    """Connect to an address that was itself checked. Checking the name first and letting the HTTP
    library resolve it again would leave room for a second, different answer (DNS rebinding)."""
    host, port = address
    error = OSError(f"{host} has no public address")
    for ip in public_addresses(host, port):
        try:
            return socket.create_connection((ip, port), timeout)
        except OSError as e:
            error = e
    raise error


class PublicHTTP(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(self.connection, req)

    def connection(self, host, **kw):
        made = http.client.HTTPConnection(host, **kw)
        made._create_connection = connect_public
        return made


class PublicHTTPS(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(self.connection, req)

    def connection(self, host, **kw):
        made = http.client.HTTPSConnection(host, **kw)
        made._create_connection = connect_public  # the certificate is still checked against the name
        return made


class CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed(newurl):
            raise urllib.error.URLError("redirect to an address that is not a plain web page")
        fp.read = lambda *_: b""  # urllib would read the whole body of the redirect, however large
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def get(url, accept="text/html,text/plain;q=0.9,*/*;q=0.1", limit=BYTES_MAX, seconds=30):
    """(content type, bytes, charset) of a public URL, within one deadline for the whole transfer."""
    if not allowed(url):
        raise ValueError("not a plain web address")
    end = time.monotonic() + seconds
    parts = urllib.parse.urlsplit(url)
    url = urllib.parse.urlunsplit((parts.scheme, parts.netloc.encode("idna").decode(),
                                   urllib.parse.quote(parts.path, safe="/%:@!$&'()*+,;=~-._"),
                                   urllib.parse.quote(parts.query, safe="/%:@!$&'()*+,;=~-._?"), ""))
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": accept})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), PublicHTTP, PublicHTTPS, CheckedRedirect)
    with opener.open(req, timeout=15) as r:
        body = b""
        while len(body) < limit:
            if time.monotonic() > end:
                raise TimeoutError("the page took too long")
            chunk = r.read1(65536)
            if not chunk:
                break
            body += chunk
        return r.headers.get_content_type(), body[:limit], r.headers.get_content_charset()


class Page(HTMLParser):
    """Title, description and readable text of an HTML page."""
    SKIP = {"script", "style", "noscript", "svg", "nav", "header", "footer", "aside", "form", "button",
            "iframe", "template", "select"}
    BLOCK = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "tr", "br", "pre", "section", "blockquote", "td"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.about, self.body, self.main = "", "", [], []
        self.skip = self.inside = 0
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            if (a.get("name") or a.get("property") or "").lower() in ("description", "og:description") and not self.about:
                self.about = a.get("content") or ""
        elif tag == "title":
            self.in_title = not self.title
        elif tag in self.SKIP:
            self.skip += 1
        elif tag in ("article", "main"):
            self.inside += 1
        if tag in self.BLOCK:
            self.add("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in ("article", "main"):
            self.inside = max(0, self.inside - 1)
        if tag in self.BLOCK:
            self.add("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip:
            self.add(data)

    def add(self, data):
        self.body.append(data)
        if self.inside:
            self.main.append(data)

    def read(self):
        main, body = tidy("".join(self.main)), tidy("".join(self.body))
        text = main if len(main) >= 200 else body
        about = tidy(self.about)
        return tidy(self.title).replace("\n", " ")[:300], (about + "\n" + text if about and about not in text else text)


def tidy(text):
    text = unicodedata.normalize("NFKC", text)  # posts set headings in mathematical bold letters
    text = "".join(c for c in text if c in "\n\t" or c.isprintable())
    lines = (re.sub(r"\s+", " ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def read_link(url):
    parts = urllib.parse.urlsplit(url)
    repo = re.fullmatch(r"/([\w.-]+)/([\w.-]+?)(?:\.git)?/?", parts.path) if parts.hostname in (
        "github.com", "www.github.com") else None
    if repo:  # the README is the page; github.com wraps it in a megabyte of interface
        for name in ("README.md", "readme.md", "README.rst", "README"):
            try:
                _, raw, _ = get(f"https://raw.githubusercontent.com/{repo[1]}/{repo[2]}/HEAD/{name}")
            except urllib.error.HTTPError as e:
                e.close()
                if e.code == 404:
                    continue
                raise
            text = re.sub(r"<!--.*?-->|!\[[^\]]*\]\([^)]*\)|<[^>]+>", " ", raw[:300_000].decode("utf-8", "replace"), flags=re.S)
            return f"{repo[1]}/{repo[2]}", tidy(html.unescape(text))
    kind, raw, charset = get(url)
    try:
        text = raw.decode(charset or "utf-8", "replace")
    except LookupError:
        text = raw.decode("utf-8", "replace")
    if kind in ("text/html", "application/xhtml+xml"):
        page = Page()
        page.feed(text)
        page.close()
        return page.read()
    if kind in ("text/plain", "text/markdown"):
        return "", tidy(text)
    return "", ""  # a PDF, an archive, a video: nothing readable here


def read_link_apart(url, seconds=60):
    """read_link in a process of its own. Parsing a hostile page can take hours or crash the parser,
    and neither may hold up the rest of the run."""
    done = subprocess.run([sys.executable, "-B", __file__, url], capture_output=True, text=True, timeout=seconds)
    if done.returncode:
        raise ValueError("unreadable page")
    title, text = json.loads(done.stdout)
    return title, text


def oembed(ident):
    """(username, name, text) of a public post, from the endpoint X offers for embedding. Free of charge."""
    query = urllib.parse.urlencode({"omit_script": 1, "url": f"https://x.com/i/status/{ident}"})
    _, raw, _ = get("https://publish.x.com/oembed?" + query, accept="application/json")
    obj = json.loads(raw)
    user = re.search(r"\.com/(\w{1,20})$", obj.get("author_url") or "")
    body = re.search(r"<p[^>]*>(.*?)</p>", obj.get("html") or "", re.S)
    text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", body[1]))) if body else ""
    text = re.sub(r"(?:https?://t\.co/|pic\.twitter\.com/|pic\.x\.com/)\w+", "", text)
    return user[1] if user else "", str(obj.get("author_name") or "")[:80], tidy(text)


# ---------- images ----------

def ocr_binary(data):
    """The Vision helper, compiled once from ocr.swift; None where Swift is not installed."""
    source, target = Path(__file__).with_name("ocr.swift"), data / "bin" / "ocr"
    try:
        if target.exists() and target.stat().st_mtime >= source.stat().st_mtime:
            return target
        target.parent.mkdir(mode=0o700, exist_ok=True)
        built = subprocess.run(["swiftc", "-O", str(source), "-o", str(target)], capture_output=True, timeout=300)
        return target if built.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def image_text(lines):
    """Join recognised lines, or nothing when most of the picture was guesswork (handwriting, textures)."""
    lines = [(str(t).strip(), float(c)) for t, c in lines]
    lines = [(t, c) for t, c in lines if sum(ch.isalnum() for ch in t) >= 2]
    sure = [t for t, c in lines if c >= .5]
    words = sum(len(t.split()) for t in sure)
    return "\n".join(sure) if words >= 4 and len(sure) >= .6 * len(lines) else ""


def read_images(binary, urls):
    """{url: text} for downloaded images; a URL that could not be read is absent."""
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        paths = {}

        def load(job):
            k, url = job
            kind, raw, _ = get(url, accept="image/*", limit=12_000_000)
            if kind.startswith("image/"):
                path = Path(tmp) / f"{k}.img"
                path.write_bytes(raw)
                paths[str(path)] = url
        with ThreadPoolExecutor(4) as pool:
            for job in [pool.submit(load, j) for j in enumerate(urls)]:
                try:
                    job.result()
                except Exception:
                    pass  # absent from the result, so it is recorded as a failed try
        if paths:
            try:
                run = subprocess.run([str(binary), *paths], capture_output=True, text=True, timeout=30 * len(paths))
                for line in run.stdout.splitlines():
                    item = json.loads(line)
                    out[paths[item["path"]]] = image_text(item["lines"])
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                pass  # recorded as one failed try for each picture that gave nothing
    return out


# ---------- what each post points to ----------

def article(raw):
    """(title, text) of the X article a post carries, whatever the API calls its text field."""
    obj = raw.get("article")
    if not isinstance(obj, dict):
        return None
    title = obj.get("title") if isinstance(obj.get("title"), str) else ""
    texts = [v for k, v in obj.items() if k != "title" and isinstance(v, str) and len(v) > 40]
    return title, max(texts, key=len, default="")


def sources(row):
    """[(kind, ref)] a post points to."""
    out = []
    try:
        raw = json.loads(row["raw"] or "{}")
        links, media = json.loads(row["links"] or "[]"), json.loads(row["media"] or "[]")
    except (ValueError, TypeError):
        return out
    if not isinstance(raw, dict):
        return out
    if article(raw):
        out.append(("article", row["id"]))
    for item in (raw.get("entities") or {}).get("urls") or []:
        found = STATUS.match(item.get("expanded_url") or "")
        if found and not found[2] and found[1] != row["id"]:
            out.append(("quote", found[1]))
    out += [("link", u) for u in links[:5] if isinstance(u, str) and u.startswith(("https://", "http://"))]
    out += [("image", m["url"]) for m in media[:IMAGES_MAX]
            if isinstance(m, dict) and m.get("type") == "photo" and isinstance(m.get("url"), str)]
    return list(dict.fromkeys(out))


def run(con, data, args):
    done = {(r["id"], r["kind"], r["ref"]): (r["text"], r["tries"], r["at"])
            for r in con.execute("SELECT id, kind, ref, text, tries, at FROM extras")}
    today = dt.date.today().isoformat()
    online = os.environ.get("XB_ENRICH", "1") != "0"
    counts, jobs, images, nameless = {}, [], [], []

    def store(ident, kind, ref, title, text):
        old = done.get((ident, kind, ref))
        con.execute("INSERT OR REPLACE INTO extras VALUES (?,?,?,?,?,?,?)",
                    (ident, kind, ref, title, None if text is None else text[:TEXT_MAX],
                     dt.datetime.now().isoformat(timespec="seconds"), (old[1] if old else 0) + 1))
        if text:
            counts[kind] = counts.get(kind, 0) + 1

    for row in con.execute("SELECT * FROM tweets ORDER BY first_seen DESC, id DESC").fetchall():
        if row["username"] == "i":
            nameless.append(row["id"])
        for kind, ref in sources(row):
            old = done.get((row["id"], kind, ref))
            if kind == "article":
                title, text = article(json.loads(row["raw"]))
                if not old or (old[0] or "") != text[:TEXT_MAX]:
                    store(row["id"], kind, ref, title, text)
            elif not old or (old[0] is None and old[1] < TRIES and old[2][:10] != today):
                (images if kind == "image" else jobs).append((row["id"], kind, ref))
    con.commit()
    if not online:
        print("XB_ENRICH=0: links, quoted posts, images and author names not read")
        return
    if (jobs or images or nameless) and not public_addresses("publish.x.com", 443):
        print("no network: links, quoted posts and images wait for the next run", file=sys.stderr)
        return  # and no try is counted against them
    if args.limit:
        jobs, images, nameless = jobs[:args.limit], images[:args.limit], nameless[:args.limit]

    def attempt(work):
        def call(job):
            try:
                return job, work(job)
            except Exception as e:  # whatever a page did, it is that page's failure and is recorded as one
                if isinstance(e, urllib.error.HTTPError):
                    e.close()
                return job, None
        return call

    with ThreadPoolExecutor(6) as pool:
        for ident, found in pool.map(attempt(oembed), nameless):
            if found and found[0]:
                con.execute("UPDATE tweets SET username=?, name=?, url=? WHERE id=?",
                            (found[0], found[1], f"https://x.com/{found[0]}/status/{ident}", ident))
                counts["author"] = counts.get("author", 0) + 1
        con.commit()
        read = attempt(lambda j: ((lambda u, n, t: (f"@{u}", t))(*oembed(j[2])) if j[1] == "quote" else read_link_apart(j[2])))
        for k, ((ident, kind, ref), found) in enumerate(pool.map(read, jobs)):
            store(ident, kind, ref, *(found or (None, None)))
            if k % 20 == 19:
                con.commit()
    con.commit()
    binary = ocr_binary(data) if images else None
    if images and not binary:
        print("no Swift compiler: text in images not read", file=sys.stderr)
    for k in range(0, len(images) if binary else 0, 8):
        batch = images[k:k + 8]
        texts = read_images(binary, [ref for _, _, ref in batch])
        for ident, kind, ref in batch:
            store(ident, kind, ref, None, texts.get(ref))
        con.commit()
    print("read " + (", ".join(f"{n} {kind}(s)" for kind, n in sorted(counts.items())) or "nothing new"))


if __name__ == "__main__":  # read_link_apart
    json.dump(read_link(sys.argv[1]), sys.stdout)
