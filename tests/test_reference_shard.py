"""
Checks on the one-shard deploy of reference.aspose.org (scripts/reference_shard), with a fake bucket.

Run from repo root:
    python -m pytest tests/test_reference_shard.py -v
"""

import gzip
import hashlib
import io
import subprocess
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from reference_shard import audit, changes, cli, inventory, ledger, llms_merge, published, purge, sitemap_merge, snapshot, upload  # noqa: E402
from reference_shard import write_scope  # noqa: E402
from reference_shard.common import Stop, check_shard  # noqa: E402
from reference_shard.store import S3Store, plain  # noqa: E402

BASE = "https://reference.aspose.org"
LANGS = ["en", "de"]


class Error(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeClient:
    """The parts of the S3 client the store uses."""

    def __init__(self, objects=None):
        self.objects, self.broken, self.fail_put = {}, None, None
        for key, data in (objects or {}).items():
            self.add(key, data)

    def add(self, key, data, **meta):
        meta.setdefault("ContentType", "text/html")
        self.objects[key] = (data if isinstance(data, bytes) else data.encode(), meta)

    def _find(self, key):
        if self.broken:
            raise Error(self.broken)
        if key not in self.objects:
            raise Error("404")
        return self.objects[key]

    def head_object(self, Bucket, Key):
        data, meta = self._find(Key)
        return dict(meta, ETag=f'"{hashlib.md5(data).hexdigest()}"', ContentLength=len(data), Metadata=meta.get("Metadata", {}))

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self._find(Key)[0])}

    def get_object_acl(self, Bucket, Key):
        return {"Grants": [{"Grantee": {"URI": "x/AllUsers"}, "Permission": "READ"}]}

    def list_objects_v2(self, Bucket, Prefix, Delimiter="", **_):
        found, folders = [], set()
        for key, (data, _) in sorted(self.objects.items()):
            if key.startswith(Prefix):
                rest = key[len(Prefix):]
                if Delimiter and Delimiter in rest:
                    folders.add(Prefix + rest.split(Delimiter)[0] + Delimiter)
                else:
                    found.append({"Key": key, "ETag": f'"{hashlib.md5(data).hexdigest()}"'})
        return {"Contents": found, "CommonPrefixes": [{"Prefix": f} for f in sorted(folders)]}

    def copy_object(self, Bucket, Key, CopySource, MetadataDirective="COPY", **meta):
        data, kept = self._find(CopySource["Key"])
        if MetadataDirective == "COPY":
            self.objects[Key] = (data, dict(kept))
        else:
            self.put_object(Bucket=Bucket, Key=Key, Body=data, **meta)

    def put_object(self, Bucket, Key, Body, **meta):
        if Key == self.fail_put:
            self.fail_put = None
            raise Error("500")
        meta.pop("ACL", None)
        self.objects[Key] = (Body, meta)
        return {"ETag": f'"{hashlib.md5(Body).hexdigest()}"'}


def store_with(objects=None):
    client = FakeClient(objects)
    store = S3Store("production", client=client)
    return store, client


def tree(root: Path, files: dict):
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return root


class Temp(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.dir = Path(self._dir.name)
        self.addCleanup(self._dir.cleanup)


class Names(Temp):
    def test_unknown_and_malformed_shards_stop(self):
        content = tree(self.dir, {"en/imaging/go/_index.md": "---\n---\n"})
        self.assertEqual(check_shard("imaging/go", content), ("imaging", "go"))
        for bad in ("imaging/cobol", "imaging", "", "../x/y", "imaging/go; rm -rf /"):
            with self.assertRaises(Stop, msg=bad):
                check_shard(bad, content)


class HomePages(Temp):
    def content(self):
        return tree(self.dir, {f"{lang}/{shard}/_index.md": "---\n---\n" for lang in LANGS
                               for shard in ("imaging/go", "imaging/net", "diagram/net")}
                    | {f"{lang}/{family}/_index.md": "---\n---\n" for lang in LANGS for family in ("imaging", "diagram")})

    def test_prune_removes_unpublished_platforms_and_empty_families(self):
        content = self.content()
        published.prune(content, ["en"], {("en", "imaging", "go")})
        self.assertTrue((content / "en/imaging/go/_index.md").is_file())
        self.assertFalse((content / "en/imaging/net").exists())
        self.assertFalse((content / "en/diagram").exists())
        self.assertTrue((content / "de/diagram").exists())

    def test_gate(self):
        content = self.content()
        new = {"en": '<a href="/imaging/go/">g</a><a href=/imaging/net/>n</a>'}
        old = {"en": '<a href="/imaging/net/">n</a><a href="/gone/">x</a>'}
        live = {"imaging/go/index.html", "imaging/net/index.html"}
        report = published.gate_home(new, old, live.__contains__, "production", "imaging/go", content)
        self.assertEqual(report["en"], {"added": ["/imaging/go/"], "removed": ["/gone/"]})
        for broken in ({"en": '<a href="/imaging/go/">g</a>'},                               # a live link lost
                       {"en": new["en"] + '<a href="/imaging/dart/">d</a>'},                # a dead link
                       {"en": '<a href="/imaging/net/">n</a>'},                             # shard not linked
                       {}):                                                                 # a language lost
            with self.assertRaises(Stop, msg=str(broken)):
                published.gate_home(broken, old, live.__contains__, "production", "imaging/go", content)
        # a language without the family page shows no platform of it on the home, so none is required there
        (content / "en/imaging/_index.md").unlink()
        published.gate_home({"en": ""}, {"en": ""}, live.__contains__, "production", "imaging/go", content)
        # a rollback may take away what it names, and nothing else
        published.gate_home({"en": ""}, {"en": '<a href="/imaging/go/">g</a>'}, live.__contains__, "production", "",
                            content, may_remove={"imaging/go"})
        with self.assertRaises(Stop):
            published.gate_home({"en": ""}, {"en": '<a href="/imaging/net/">n</a>'}, live.__contains__, "production",
                                "", content, may_remove={"imaging/go"})


class WriteList(Temp):
    def test_shared_files_are_left_alone(self):
        public = tree(self.dir, {
            "imaging/go/index.html": "a", "de/imaging/go/probe/index.html": "a", "imaging/go.md": "a",
            "imaging/net/index.html": "another shard", "imaging/index.xml": "feed", "llms.txt": "l",
            "media/logo.png": "existing asset", "en.search.abc.js": "new asset", "robots.txt": "r",
            "old/address/index.html": '<meta http-equiv="refresh" content="0; url=/imaging/go/">'})
        existing = {"media/logo.png": "1", "imaging/index.xml": "2"}
        write, skipped = write_scope.split(public, "shard", "imaging/go", existing, LANGS)
        self.assertEqual(sorted(write), ["de/imaging/go/probe/index.html", "en.search.abc.js", "imaging/go.md",
                                         "imaging/go/index.html", "old/address/index.html"])
        self.assertIn("media/logo.png", skipped)
        self.assertIn("imaging/index.xml", skipped)

    def test_home_job(self):
        public = tree(self.dir, {"index.html": "h", "de/index.html": "h", "de/404.html": "n",
                                 "imaging/index.html": "f", "imaging/index.xml": "feed", "ai-agents/index.html": "a",
                                 "sitemap.xml": "s"})
        write, _ = write_scope.split(public, "home", "imaging/go", {"imaging/index.xml": "x", "index.html": "y"}, LANGS,
                                     {"imaging"})
        self.assertEqual(sorted(write), ["ai-agents/index.html", "de/404.html", "de/index.html", "imaging/index.html",
                                         "index.html"])

    def test_audit_allows_only_written_keys_and_the_ledger(self):
        changed = audit.changes({"a": "1", "b": "1", "c": "1"}, {"a": "1", "b": "2", "d": "1",
                                                                  "_deploy-state/current.json": "1"})
        self.assertEqual(changed, {"b", "c", "d", "_deploy-state/current.json"})
        self.assertEqual([k for k in sorted(changed) if not write_scope.allowed_change(k, {"b", "d"})], ["c"])


class Snapshot(Temp):
    def test_publish_keeps_headers_and_restore_is_byte_exact(self):
        old = gzip.compress(b"old home", mtime=0)
        store, client = store_with()
        client.add("index.html", old, ContentEncoding="gzip", Metadata={"md5chksum": "x"})
        changed = snapshot.publish(store, {"index.html": b"new home"}, {}, self.dir, [])
        self.assertEqual(list(changed), ["index.html"])
        data, meta = client.objects["index.html"]
        self.assertEqual(gzip.decompress(data), b"new home")
        self.assertEqual((meta["ContentEncoding"], meta["ContentType"]), ("gzip", "text/html"))
        snapshot.restore(store, self.dir)
        self.assertEqual(client.objects["index.html"][0], old)

    def test_a_second_save_keeps_the_first_copy(self):
        store, client = store_with({"a.txt": "first"})
        snapshot.save(store, ["a.txt"], self.dir)
        client.add("a.txt", "half written")
        snapshot.save(store, ["a.txt"], self.dir)
        snapshot.restore(store, self.dir)
        self.assertEqual(client.objects["a.txt"][0], b"first")

    def test_nothing_is_written_if_the_file_moved_on(self):
        store, client = store_with({"a.txt": "live"})
        with self.assertRaises(Stop):
            snapshot.publish(store, {"a.txt": b"new"}, {"a.txt": "stale-etag"}, self.dir, [])
        self.assertEqual(client.objects["a.txt"][0], b"live")

    def test_a_failed_write_puts_everything_back(self):
        import time
        original, time.sleep = time.sleep, lambda s: None
        self.addCleanup(setattr, time, "sleep", original)
        store, client = store_with({"a.txt": "a", "b.txt": "b"})
        client.fail_put = "b.txt"
        client.put_object, real = (lambda **kw: (_ for _ in ()).throw(Error("500"))
                                   if kw["Body"] == b"B" else real(**kw)), client.put_object
        with self.assertRaises(Stop):
            snapshot.publish(store, {"a.txt": b"A", "b.txt": b"B"}, {}, self.dir, [])
        self.assertEqual((client.objects["a.txt"][0], client.objects["b.txt"][0]), (b"a", b"b"))


def url(path, date="2026-01-01", alternates=()):
    links = "".join(f'<xhtml:link rel="alternate" hreflang="x" href="{BASE}/{a}"/>' for a in alternates)
    return f"<url><loc>{BASE}/{path}</loc><lastmod>{date}</lastmod>{links}</url>"


def urlset(*entries):
    return '<?xml version="1.0"?><urlset xmlns="x">' + "".join(entries) + "</urlset>"


def exists_in(*paths):
    keys = {p + "index.html" for p in paths}
    return keys.__contains__


class Compressed(Temp):
    def test_a_sitemap_stored_plain_is_rewritten_compressed_once_without_downloading_it(self):
        store, client = store_with({"en/sitemap.xml": "<x/>"})
        etag = store.head("en/sitemap.xml")["ETag"]
        self.assertFalse(cli.same_as_live("en/sitemap.xml", b"<x/>", etag, {}))
        read = []
        real = client.get_object
        client.get_object = lambda **call: read.append(call["Key"]) or real(**call)
        written = snapshot.publish(store, {"en/sitemap.xml": b"<x/>"}, {}, self.dir, [])
        self.assertEqual((list(written), read), (["en/sitemap.xml"], []))
        data, meta = client.objects["en/sitemap.xml"]
        self.assertEqual((gzip.decompress(data), meta["ContentEncoding"]), (b"<x/>", "gzip"))
        self.assertTrue(cli.same_as_live("en/sitemap.xml", b"<x/>", written["en/sitemap.xml"], {}))
        self.assertEqual(snapshot.publish(store, {"en/sitemap.xml": b"<x/>"}, {}, self.dir / "again", []), {})
        snapshot.restore(store, self.dir)
        self.assertEqual(client.objects["en/sitemap.xml"][0], b"<x/>")
        self.assertNotIn("ContentEncoding", client.objects["en/sitemap.xml"][1])

    def test_records_decide_and_only_the_unknown_is_read(self):
        record = {"a.txt": {"plain": hashlib.sha256(b"old").hexdigest(), "etag": "e1"}}
        self.assertTrue(cli.same_as_live("a.txt", b"old", "e1", record))
        self.assertFalse(cli.same_as_live("a.txt", b"new", "e1", record))
        self.assertFalse(cli.same_as_live("a.txt", b"new", None, record))
        self.assertIsNone(cli.same_as_live("a.txt", b"new", "e2", record))


class Sitemap(Temp):
    TEXT = urlset(url("imaging/"), url("imaging/go/"), url("imaging/net/"))
    EMPTY = {"added": [], "updated": [], "removed_outside": []}

    def content(self):
        return tree(self.dir, {"en/imaging/_index.md": "---\n---\n", "en/imaging/go/_index.md": "---\n---\n",
                               "en/imaging/net/_index.md": "---\n---\n", "en/imaging/net/Old.md": "---\ndraft: true\n---\n",
                               "en/diagram/net/_index.md": "---\n---\n"})

    def test_complete_passes_and_a_missing_or_extra_entry_fails(self):
        exists = exists_in("imaging/", "imaging/go/", "imaging/net/")
        content = self.content()

        def verify(text):
            return sitemap_merge.verify("en", "production", text, content, "imaging/go", exists, self.EMPTY,
                                        {"imaging/go"})

        self.assertEqual((verify(self.TEXT)["listed"], verify(self.TEXT)["in_content_not_deployed"]), (3, 2))
        for broken in (self.TEXT.replace(url("imaging/net/"), ""),
                       self.TEXT.replace("</urlset>", url("nowhere/") + "</urlset>")):
            with self.assertRaises(Stop):
                verify(broken)

    def test_expected_pages_follow_the_content_rules(self):
        content = tree(self.dir, {"de/imaging/go/Image Probe.md": "---\n---\n",
                                  "de/imaging/go/Value.md": "---\n_build:\n  list: never\n---\n"})
        self.assertEqual(sitemap_merge.expected_keys(content, "de"),
                         {"de/imaging/index.html", "de/imaging/go/index.html", "de/imaging/go/image-probe/index.html"})


def block(path, body="text"):
    return f"# T\nURL: {BASE}/{path}\n{body}"


def bullet(path, text="d"):
    return f"- [T]({BASE}/{path}llms.txt): {text}"


class Llms(Temp):
    KNOWN = {"imaging/go", "imaging/net", "imaging/typescript", "diagram/net"}

    def test_unpublished_platforms_leave_list_lines_and_inline_links(self):
        hidden = llms_merge.Published({"imaging/net"}, self.KNOWN, "production")
        text = (f"- [F]({BASE}/diagram/): d\n  - Platforms: [N]({BASE}/diagram/net/)\n"
                f"- [F]({BASE}/imaging/): i\n  - Platforms: [N]({BASE}/imaging/net/), [T]({BASE}/imaging/typescript/)")
        self.assertEqual(llms_merge.filter_lines(text, hidden),
                         f"- [F]({BASE}/imaging/): i\n  - Platforms: [N]({BASE}/imaging/net/)")

    def test_round_trip_failure_stops(self):
        with self.assertRaises(Stop):
            llms_merge.split_full("junk\n" + block("a/"), "production")


class Purge(unittest.TestCase):
    def test_home_urls_are_exact_and_the_family_is_one_prefix(self):
        keys = ["index.html", "de/index.html", "imaging/index.html", "llms.txt"]
        found = dict(purge.targets("production", keys, "imaging/go", LANGS))
        self.assertEqual(found, {f"{BASE}/": True, f"{BASE}/de/": True, f"{BASE}/llms.txt": True,
                                 f"{BASE}/imaging/*": False, f"{BASE}/de/imaging/*": False})

    def test_a_refused_purge_stops(self):
        def refuse(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 403, "no", {}, None)
        import time
        original, time.sleep = time.sleep, lambda s: None
        self.addCleanup(setattr, time, "sleep", original)
        with self.assertRaises(Stop):
            purge.purge([(f"{BASE}/", True)], "key", refuse)


class Upload(Temp):
    RULES = ('[[deployment.matchers]]\npattern = "^.+\\\\.(js|css|svg)$"\ncacheControl = "max-age=9"\ngzip = true\n'
             '[[deployment.matchers]]\npattern = "^.+\\\\.(html|json)$"\ngzip = true\n')

    def rules(self):
        tree(self.dir, {"site.toml": self.RULES})
        return upload.matchers(self.dir / "site.toml")

    def test_headers_follow_the_site_config_and_the_first_matcher_wins(self):
        rules = self.rules()
        raw, meta = upload.stored("css/a.css", b"body{}", rules)
        self.assertEqual((meta["ContentType"], meta["ContentEncoding"], meta["CacheControl"]),
                         ("text/css", "gzip", "max-age=9"))
        self.assertEqual(gzip.decompress(raw), b"body{}")
        self.assertEqual(meta["Metadata"]["md5chksum"], hashlib.md5(raw).hexdigest())
        raw, meta = upload.stored("en/sitemap.xml", b"<x/>", rules)
        self.assertEqual((gzip.decompress(raw), meta["ContentType"], meta["ContentEncoding"]),
                         (b"<x/>", "application/rss+xml", "gzip"))
        with self.assertRaises(Stop):
            upload.stored("a.exe", b"", rules)

    def test_only_the_folders_of_the_files_are_listed(self):
        keys = ["imaging/go/index.html", "de/imaging/go/x/index.html", "imaging/go.md", "css/a.css", "index.html"]
        self.assertEqual(upload.folders(keys, "imaging/go", LANGS),
                         [("", "/"), ("css/", "/"), ("de/imaging/go/", ""), ("imaging/", "/"), ("imaging/go/", "")])

    def test_only_what_differs_is_sent_and_a_second_run_sends_nothing(self):
        public = tree(self.dir / "public", {"imaging/go/index.html": "new", "imaging/go/a.md": "same"})
        store, client = store_with({"index.html": "home", "imaging/go/a.md": "same", "imaging/go/old.md": "kept"})
        keys = ["imaging/go/a.md", "imaging/go/index.html"]
        folders = upload.folders(keys, "imaging/go", LANGS)
        sent = upload.upload(store, public, keys, store.listing_in(folders), self.rules())
        self.assertEqual(sent, ["imaging/go/index.html"])
        self.assertEqual(gzip.decompress(client.objects["imaging/go/index.html"][0]), b"new")
        self.assertIn("imaging/go/old.md", client.objects)      # nothing is deleted
        self.assertEqual(upload.upload(store, public, keys, store.listing_in(folders), self.rules()), [])


class ContentCheck(Temp):
    def test_the_check_compares_with_what_was_written_and_reads_no_storage(self):
        asked = []
        run = mock.Mock(environment="staging")
        with mock.patch.object(cli, "serves", lambda item: asked.append(item) or True):
            cli.check_content(run, {"en/sitemap.xml": b"<x/>", "imaging/index.html": b"page"})
        self.assertEqual(sorted(asked), [("https://reference-qa.aspose.org/en/sitemap.xml", b"<x/>"),
                                         ("https://reference-qa.aspose.org/imaging/", b"page")])
        self.assertEqual(run.store.mock_calls, [])

    def test_a_stale_address_is_purged_again(self):
        run = mock.Mock(environment="staging")
        answers = {"sitemap.xml": [False, True], "note.txt": [True]}
        with mock.patch.object(cli, "serves", lambda item: answers[item[0].rsplit("/", 1)[1]].pop(0)), \
                mock.patch.object(cli, "cache_state", return_value="HIT"), mock.patch.object(cli.time, "sleep"), \
                mock.patch.object(purge, "purge") as purged:
            cli.check_content(run, {"sitemap.xml": b"new", "note.txt": b"small"})
        purged.assert_called_once_with([("https://reference-qa.aspose.org/sitemap.xml", True)])


class Addresses(unittest.TestCase):
    def test_only_new_links_and_the_changed_shards_are_asked_for(self):
        def home(*paths):
            return "".join(f'<a href="{p}">x</a>' for p in paths)

        host = "https://reference.aspose.org"
        composed = {"en/sitemap.xml": f"<loc>{host}/imaging/go/a/</loc><loc>{host}/note/rust/b/</loc>"}
        found = cli.publish_addresses(
            "production", composed,
            {"en": home("/imaging/", "/imaging/go/", "/note/", "/note/rust/", "/pdf/net/"), "de": home("/de/imaging/go/")},
            {"en": home("/imaging/", "/note/", "/note/rust/"), "de": home("/de/imaging/go/")},
            {"imaging/go"}, ["en", "de"])
        self.assertEqual([u.removeprefix(host) for u in found],
                         ["/de/imaging/go/", "/imaging/", "/imaging/go/", "/imaging/go/a/", "/pdf/net/"])


class Changes(unittest.TestCase):
    OLD = "a" * 40

    def released(self):
        return {s: {"commit": self.OLD} for s in ("imaging/go", "imaging/net", "note/rust")} | {
            "pdf/net": {"commit": "bootstrap"}}

    def run_with(self, *files):
        return changes.changed(self.released(), "b" * 40, lambda old, new: list(files))

    def test_only_shards_whose_content_changed_are_chosen(self):
        root = "content/reference.aspose.org"
        self.assertEqual(self.run_with(f"{root}/de/imaging/go/x.md", f"{root}/en/note/rust.md")[0],
                         ["imaging/go", "note/rust"])
        self.assertEqual(self.run_with(f"{root}/en/imaging/_index.md")[0], ["imaging/go", "imaging/net"])
        self.assertEqual(self.run_with(f"{root}/en/pdf/net/x.md")[0], [])       # no commit to compare with

    def test_shared_files_are_reported_not_acted_on(self):
        chosen, notes = self.run_with("layouts/_default/single.html", "content/reference.aspose.org/en/3d/go/a.md")
        self.assertEqual(chosen, [])
        text = " ".join(notes)
        for words in ("layouts/_default/single.html", "shard=all", "pdf/net", "3d/go/a.md"):
            self.assertIn(words, text)


class Sections(Temp):
    def test_folders_without_an_index_page_get_their_pages(self):
        every = tree(self.dir / "all", {"ar/html/python/Attr.md": "a", "ar/imaging/_index.md": "i",
                                        "ar/imaging/net/Probe.md": "p", "ar/note/_index.md": "n",
                                        "ar/note/rust/_index.md": "r", "ar/note/rust/Page.md": "x"})
        content = tree(self.dir / "some", {"ar/imaging/_index.md": "i", "ar/note/_index.md": "n",
                                           "ar/note/rust/_index.md": "r"})
        added = published.complete_sections(content, every, ["ar", "de"])
        self.assertEqual([Path(f).relative_to(content).as_posix() for f in added],
                         ["ar/html/python/Attr.md", "ar/imaging/net/Probe.md"])
        self.assertTrue((content / "ar/html/python/Attr.md").is_file())
        self.assertTrue((content / "ar/imaging/net/Probe.md").is_file())
        self.assertFalse((content / "ar/note/rust/Page.md").exists())

        # an unpublished platform without an index page is still left out
        published.prune(content, ["ar"], {("ar", "html", "python")})
        self.assertTrue((content / "ar/html/python/Attr.md").is_file())
        self.assertFalse((content / "ar/imaging/net").exists())

    def test_added_pages_go_out_again(self):
        every = tree(self.dir / "all", {"ar/html/python/Attr.md": "a", "ar/note/_index.md": "n"})
        content = tree(self.dir / "some", {"ar/note/_index.md": "n"})
        published.remove_added(published.complete_sections(content, every, ["ar"]))
        self.assertFalse((content / "ar/html").exists())
        self.assertTrue((content / "ar/note/_index.md").is_file())


class EndToEnd(Temp):
    """The steps in workflow order on a two-shard site: imaging/net is live, imaging/go is being added."""

    ENVIRONMENT, SITE = "production", BASE      # SITE: the host in sitemaps; LLM files always name production
    CONFIG = ('disableLanguages = []\n[languages.en]\nweight = 1\n[languages.de]\nweight = 2\n'
              "[[deployment.matchers]]\npattern = '^.+[.](html|json)$'\ngzip = true\n")
    HOME = '<a href="/imaging/">i</a><a href="/imaging/net/">n</a>'
    NEW_HOME = HOME + '<a href="/imaging/go/">g</a>'
    ROOT = "content/reference.aspose.org/"

    def setUp(self):
        super().setUp()
        import os
        previous = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, previous)
        self.checkout()
        index = "".join(f"<sitemap><loc>{self.SITE}/{l}/sitemap.xml</loc><lastmod>2026-01-01</lastmod></sitemap>"
                        for l in LANGS)
        self.index = f"<sitemapindex>{index}</sitemapindex>"
        net = bullet("imaging/net/")
        live = {
            "index.html": self.HOME, "de/index.html": "de", "imaging/index.html": "f", "imaging/net/index.html": "n",
            "llms.txt": self.root_index(net),
            "llms-full.txt": self.full(block("imaging/net/")), "imaging/llms.txt": self.family(net),
            "imaging/net/llms.txt": "x", "imaging.md": "m", "imaging.txt": "m", "index.md": "m", "index.txt": "m",
            "llms-manifest.json": json.dumps({"files": ["imaging.md", "imaging/net.md"]}),
            "en/sitemap.xml": self.urlset(url(""), url("imaging/"), url("imaging/net/")), "de/sitemap.xml": self.urlset(url("de/")),
            "sitemap.xml": self.index, "media/logo.png": "logo"}
        self.store, self.client = store_with()
        for key, body in live.items():
            self.client.add(key, body)

    def urlset(self, *entries):
        return urlset(*entries).replace(f"<loc>{BASE}/", f"<loc>{self.SITE}/").replace(f'href="{BASE}/', f'href="{self.SITE}/')

    def root_index(self, *lines):
        return "\n\n## ".join(["# Site", "Aspose.Imaging\n" + "\n".join([bullet("imaging/"), *lines])])

    def family(self, *lines):
        return "\n".join(["# F", "", "## Products", *lines, "", "## Pages", "- p"])

    def full(self, *platforms):
        return llms_merge.SEPARATOR.join([block("", f"- [F]({BASE}/imaging/): i"), block("imaging/", "f"), *platforms])

    def checkout(self):
        """Every job starts from a fresh checkout; prune() deletes from it."""
        for tree_root in (self.ROOT, "all/" + self.ROOT):
            tree(self.dir, {tree_root + p: "---\n---\n" for p in (
                "en/_index.md", "en/imaging/_index.md", "en/imaging/go/_index.md", "en/imaging/net/_index.md",
                "de/_index.md")} | {"configs/reference.aspose.org.toml": self.CONFIG})

    def step(self, name, publish=False, state="state", shard="imaging/go", code=0, extra=()):
        arguments = [name, "--environment", self.ENVIRONMENT, "--shard", shard, "--state", state, *extra]
        self.assertEqual(cli.main(arguments + (["--publish"] if publish else []), self.store), code, name)

    def build(self, folder, files):
        import shutil
        shutil.rmtree(folder, ignore_errors=True)
        tree(Path(folder), files)

    def builds(self, sitemap, llms):
        self.build("public-sitemap", sitemap | {"sitemap.xml": self.index})
        self.build("llms-output/reference.aspose.org", llms)

    def release_job(self, publish, state, shard="imaging/go"):
        line, family = bullet(shard + "/"), shard.split("/")[0]
        self.checkout()
        self.builds({"en/sitemap.xml": self.urlset(url(shard + "/")), "de/sitemap.xml": self.urlset(url("de/"))},
                    {f"{shard}/llms.txt": "g", f"{shard}.md": "g", "llms.txt": self.root_index(line),
                     "llms-full.txt": self.full(block(shard + "/")), f"{family}/llms.txt": self.family(line),
                     "llms-manifest.json": json.dumps({"files": [f"{shard}.md"]})})
        self.step("resolve", publish, state, shard)
        self.step("prune", publish, state, shard)
        self.build("public", {f"{shard}/index.html": shard, "media/logo.png": "newer logo",
                              f"{family}/index.html": "family with the shard's sidebar"})
        for name in ("shard-prepare", "shard-upload", "shard-verify", "release"):
            self.step(name, publish, state, shard)

    def publish_job(self, publish, state, home, shard="imaging/go", extra=(), code=0):
        net, go = bullet("imaging/net/"), bullet("imaging/go/")
        self.checkout()
        self.builds({"en/sitemap.xml": self.urlset(url(""), url("imaging/")), "de/sitemap.xml": self.urlset(url("de/"))},
                    {"llms.txt": self.root_index(go, net), "llms-full.txt": self.full(), "index.md": "m",
                     "index.txt": "m", "imaging.md": "m", "imaging.txt": "m", "imaging/llms.txt": self.family(go, net),
                     "llms-manifest.json": json.dumps({"files": ["imaging.md"]})})
        for name in ("plan", "segments", "prune"):
            self.step(name, publish, state, shard, extra=extra)
        self.build("public", {"index.html": home, "de/index.html": "de", "imaging/index.html": "family"})
        self.step("publish", publish, state, shard, code=code, extra=extra)

    def objects(self, public_only=True):
        return {k: v[0] for k, v in self.client.objects.items() if not (public_only and k.startswith("_deploy-state/"))}

    def run_all(self):
        self.step("bootstrap", publish=True, state="boot", shard="")
        before = self.objects()

        self.release_job(False, "dry")
        self.publish_job(False, "dry", self.NEW_HOME)
        self.assertEqual(self.objects(), before)
        self.assertIn(b"/imaging/go/", Path("dry/candidates/index.html").read_bytes())
        self.assertIn(b"imaging/go/", Path("dry/candidates/en/sitemap.xml").read_bytes())

        self.release_job(True, "real")
        self.publish_job(True, "real", self.NEW_HOME)
        after = self.objects()
        for key in ("index.html", "en/sitemap.xml", "llms.txt", "llms-full.txt", "imaging/llms.txt"):
            self.assertIn(b"imaging/go/", plain(after[key]), key)
            self.assertIn(b"imaging/net/", plain(after[key]), key)
        self.assertEqual(after["media/logo.png"], b"logo")
        self.assertIn(b"sidebar", after["imaging/index.html"])     # from the shard's build, not the home build
        self.step("verify", state="check", shard="")
        return before

    def test_bootstrap_dry_run_publish_and_rollback(self):
        from unittest import mock
        with mock.patch.object(cli, "check_urls"), mock.patch.object(cli, "check_content"), \
                mock.patch.object(purge, "purge"):
            before = self.run_all()
            published_state = ledger.Ledger(self.store).state()
            self.assertEqual(sorted(published_state["shards"]), ["imaging/go", "imaging/net"])

            # publishing again changes nothing
            unchanged = self.objects(public_only=False)
            read, real_get = [], self.client.get_object
            self.client.get_object = lambda **call: read.append(call["Key"]) or real_get(**call)
            self.publish_job(True, "real", self.NEW_HOME)
            self.client.get_object = real_get
            self.assertEqual(self.objects(public_only=False), unchanged)
            # nothing changed, so no sitemap or LLM file is downloaded again (the home pages are, for the link gate)
            self.assertEqual([k for k in read if k.endswith((".xml", ".txt", ".md", ".json"))
                              and not k.startswith("_deploy-state/")], [])

            self.publish_job(True, "back", self.HOME, shard="", extra=("--rollback-to", "1"))
            after = self.objects()
            self.assertEqual(after["imaging/index.html"], b"family")     # rebuilt: imaging lost a platform
            for key in ("index.html", "en/sitemap.xml", "llms.txt", "llms-full.txt", "imaging/llms.txt"):
                self.assertNotIn(b"imaging/go/", after[key], key)
                self.assertIn(b"imaging/net/", plain(after[key]), key)
            self.assertEqual(sorted(ledger.Ledger(self.store).state()["shards"]), ["imaging/net"])

    def test_a_full_run_records_each_shard_then_composes_from_the_ledger(self):
        from unittest import mock
        with mock.patch.object(cli, "check_urls"), mock.patch.object(cli, "check_content"), \
                mock.patch.object(purge, "purge"):
            self.step("bootstrap", publish=True, state="boot", shard="")
            for shard in ("imaging/go", "imaging/net"):     # each matrix job builds, deploys and records
                line = bullet(shard + "/")
                self.checkout()
                self.builds({"en/sitemap.xml": self.urlset(url(shard + "/")), "de/sitemap.xml": self.urlset(url("de/"))},
                            {"llms.txt": self.root_index(line), "llms-full.txt": self.full(block(shard + "/")),
                             "imaging/llms.txt": self.family(line),
                             "llms-manifest.json": json.dumps({"files": [shard + ".md"]})})
                self.build("public", {shard + "/index.html": shard})
                self.client.add(shard + "/index.html", shard)
                self.step("release", True, "full", shard=shard)
            self.publish_job(True, "full", self.NEW_HOME, shard="")
            state = ledger.Ledger(self.store).state()
            self.assertEqual(sorted(state["shards"]), ["imaging/go", "imaging/net"])
            self.assertNotEqual(state["shards"]["imaging/net"]["commit"], "bootstrap")
            self.assertIn(b"imaging/go/", plain(self.objects()["en/sitemap.xml"]))
            self.assertEqual(self.objects()["imaging/index.html"], b"f")     # the shard jobs' page stays
            self.step("verify", state="check", shard="")

    def test_a_second_run_of_a_shard_lists_nothing_and_sends_only_what_changed(self):
        from unittest import mock
        listed, sent = [], []
        real_list, real_put = self.client.list_objects_v2, self.client.put_object
        self.client.list_objects_v2 = lambda **call: listed.append(call["Prefix"]) or real_list(**call)

        def put(**call):
            if not call["Key"].startswith("_deploy-state/"):
                sent.append(call["Key"])
            return real_put(**call)

        self.client.put_object = put
        with mock.patch.object(cli, "check_urls"), mock.patch.object(cli, "check_content"), \
                mock.patch.object(purge, "purge"):
            self.step("bootstrap", publish=True, state="boot", shard="")
            self.assertEqual(listed, [])
            self.release_job(True, "first")         # no inventory yet: the shard's folders are listed
            self.publish_job(True, "first", self.NEW_HOME)
            listed.clear(), sent.clear()
            self.release_job(True, "second")
            self.publish_job(True, "second", self.NEW_HOME)
            self.assertEqual((listed, sent), ([], []))
            self.step("verify", state="check", shard="", extra=("--deep",))

    def test_uploaded_files_are_not_asked_about_again(self):
        from unittest import mock
        asked = []
        real_head = self.client.head_object
        self.client.head_object = lambda **call: asked.append(call["Key"]) or real_head(**call)
        with mock.patch.object(cli, "check_urls"), mock.patch.object(cli, "check_content"), \
                mock.patch.object(purge, "purge"):
            self.step("bootstrap", publish=True, state="boot", shard="")
            self.checkout()
            self.release_job(True, "first")
        sent = json.loads(Path("first/send-shard.json").read_text())
        self.assertTrue(sent)
        self.assertEqual(json.loads(Path("first/confirmed-shard.json").read_text()), sorted(sent))
        # nothing of the shard was asked about one by one: not before the upload (listed) and not after it
        self.assertEqual([key for key in asked if key in sent and key.startswith("imaging/go/")], [])

    def test_a_slow_phase_is_announced(self):
        import contextlib
        from unittest import mock
        timer, output = cli.Timer(), io.StringIO()
        with contextlib.redirect_stdout(output), mock.patch.object(cli.time, "monotonic", return_value=timer.last + 80):
            timer.mark("sitemap check")
        self.assertIn("::warning title=Slow phase::sitemap check", output.getvalue())

    def test_expected_keys_are_kept_by_the_content_they_come_from(self):
        content = tree(self.dir / "repo", {"en/a/b/_index.md": "---\n---\n"})
        git = lambda *a: subprocess.run(["git", "-C", str(self.dir / "repo"), "-c", "user.name=t", "-c",
                                         "user.email=t@t", *a], check=True, capture_output=True)
        git("init", "-q"), git("add", "-A"), git("commit", "-qm", "1")
        first = sitemap_merge.cached_keys(content, "en", self.dir / "cache")
        self.assertEqual(first, sitemap_merge.expected_keys(content, "en"))
        self.assertEqual(sitemap_merge.cached_keys(content, "en", self.dir / "cache"), first)
        tree(self.dir / "repo", {"en/a/b/new.md": "---\n---\n"})
        git("add", "-A"), git("commit", "-qm", "2")
        self.assertNotEqual(sitemap_merge.cached_keys(content, "en", self.dir / "cache"), first)

    def test_an_interrupted_or_outdated_inventory_is_not_trusted(self):
        rules = upload.matchers(Path("configs/reference.aspose.org.toml"))
        inventory.save_shard(self.store, "imaging/go", rules, {"a": "1"})
        self.assertEqual(inventory.shard_keys(self.store, "imaging/go", rules), {"a": "1"})
        self.assertIsNone(inventory.shard_keys(self.store, "imaging/go", rules[:0]))      # header rules changed
        inventory.mark_dirty(self.store, "imaging/go")                                    # upload started
        self.assertIsNone(inventory.shard_keys(self.store, "imaging/go", rules))
        inventory.save_shard(self.store, "imaging/go", rules, {"a": "1"})
        self.step("invalidate", shard="")                                                 # a full run
        self.assertIsNone(inventory.shard_keys(self.store, "imaging/go", rules))

    def test_a_key_off_the_write_list_is_refused(self):
        self.store.allow(["a.html"])
        self.store.put_raw("a.html", b"x", {}, True)
        self.store.put_raw("_deploy-state/x", b"x", {}, False)
        with self.assertRaises(Stop):
            self.store.put_raw("b.html", b"x", {}, True)
        self.assertNotIn("b.html", self.client.objects)

    def test_a_failed_check_after_upload_restores_the_old_files(self):
        from unittest import mock
        with mock.patch.object(cli, "check_urls"), mock.patch.object(purge, "purge"):
            with mock.patch.object(cli, "check_content"):
                self.step("bootstrap", publish=True, state="boot", shard="")
                self.release_job(True, "real")
            before = self.objects()
            with mock.patch.object(cli, "check_content", side_effect=Stop("stale")):
                self.publish_job(True, "real", self.NEW_HOME, code=1)
            self.assertEqual({k: self.objects()[k] for k in before}, before)

    def test_the_restore_drill_changes_nothing_and_stays_off_production(self):
        from unittest import mock
        with mock.patch.object(cli, "check_urls"), mock.patch.object(cli, "check_content"), \
                mock.patch.object(purge, "purge"):
            self.step("bootstrap", publish=True, state="boot", shard="")
        private = lambda Bucket, Key: {"Grants": []} if Key.startswith("_deploy-state/") else self.client.__class__ \
            .get_object_acl(self.client, Bucket, Key)
        self.client.get_object_acl = private
        before = self.objects()
        self.step("drill", state="drill", shard="", code=0 if self.ENVIRONMENT == "staging" else 1)
        self.assertEqual(self.objects(), before)

    def test_several_shards_are_deployed_and_published_once(self):
        from unittest import mock
        with mock.patch.object(cli, "check_urls"), mock.patch.object(cli, "check_content"), \
                mock.patch.object(purge, "purge"):
            self.step("bootstrap", publish=True, state="boot", shard="")
            number = ledger.Ledger(self.store).state()["number"]
            self.checkout()
            self.step("choose", True, "many", shard="imaging/net, imaging/go,imaging/go")
            chosen = json.loads(Path("many/shards.json").read_text())
            self.assertEqual(chosen, ["imaging/go", "imaging/net"])
            for shard in chosen:
                state = "many/shards/" + shard.replace("/", "--")
                Path(state).mkdir(parents=True)
                Path(state, "shards.json").write_text(Path("many/shards.json").read_text())
                self.release_job(True, state, shard)
            self.step("collect", True, "many", shard="")
            self.publish_job(True, "many", self.NEW_HOME, shard="")
            after = ledger.Ledger(self.store).state()
            self.assertEqual((after["number"], sorted(after["shards"])), (number + 1, chosen))
            for shard in chosen:
                self.assertIn(shard.encode() + b"/", plain(self.objects()["en/sitemap.xml"]))
            self.step("verify", state="check", shard="")

    def test_a_cancel_during_upload_restores_the_old_files(self):
        from unittest import mock
        with mock.patch.object(cli, "check_urls"), mock.patch.object(cli, "check_content"), \
                mock.patch.object(purge, "purge"):
            self.step("bootstrap", publish=True, state="boot", shard="")
            self.release_job(True, "real")
            before = self.objects()
            real = self.client.put_object

            def cancel_once(**call):
                if call["Key"] == "llms-full.txt":
                    self.client.put_object = real
                    raise KeyboardInterrupt
                return real(**call)

            self.client.put_object = cancel_once
            with self.assertRaises(KeyboardInterrupt):
                self.publish_job(True, "real", self.NEW_HOME)
            self.assertEqual({k: self.objects()[k] for k in before}, before)


class EndToEndOnStaging(EndToEnd):
    """Sitemaps name the staging host, the LLM files the production one."""

    ENVIRONMENT, SITE = "staging", "https://reference-qa.aspose.org"


if __name__ == "__main__":
    unittest.main()
