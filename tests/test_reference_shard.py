"""
Checks on the one-shard deploy of reference.aspose.org (scripts/reference_shard), with a fake bucket.

Run from repo root:
    python -m pytest tests/test_reference_shard.py -v
"""

import gzip
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from reference_shard import audit, cli, llms_merge, published, purge, sitemap_merge, snapshot, write_scope  # noqa: E402
from reference_shard.common import Stop, check_shard  # noqa: E402
from reference_shard.store import S3Store  # noqa: E402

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
        return dict(meta, ETag=f'"{len(data)}-{hash(data)}"', Metadata=meta.get("Metadata", {}))

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self._find(Key)[0])}

    def get_object_acl(self, Bucket, Key):
        return {"Grants": [{"Grantee": {"URI": "x/AllUsers"}, "Permission": "READ"}]}

    def put_object(self, Bucket, Key, Body, **meta):
        if Key == self.fail_put:
            self.fail_put = None
            raise Error("500")
        meta.pop("ACL", None)
        self.objects[Key] = (Body, meta)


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


class Published(Temp):
    def content(self):
        return tree(self.dir, {f"{lang}/{shard}/_index.md": "---\n---\n" for lang in LANGS
                               for shard in ("imaging/go", "imaging/net", "diagram/net")}
                    | {f"{lang}/{family}/_index.md": "---\n---\n" for lang in LANGS for family in ("imaging", "diagram")})

    def test_published_set_marker_and_this_shard(self):
        store, client = store_with({"index.html": '<a href="/imaging/net/">x</a>', "imaging/net/index.html": "p",
                                    "diagram/net/index.html": "half"})
        client.add("_deploy-incomplete/diagram/net", "incomplete")
        client.add("_deploy-incomplete/imaging/net", "incomplete")    # already linked, so it stays
        found = published.published(store, self.content(), LANGS, "production", "imaging/go")
        self.assertEqual({f"{l}/{f}/{p}" for l, f, p in found},
                         {"en/imaging/net", "en/imaging/go", "de/imaging/go"})

    def test_an_error_is_never_read_as_absent(self):
        store, client = store_with({"index.html": "x"})
        client.broken = "403"
        import time
        original, time.sleep = time.sleep, lambda s: None
        self.addCleanup(setattr, time, "sleep", original)
        with self.assertRaises(Stop):
            published.published(store, self.content(), LANGS, "production", "imaging/go")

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
        write, _ = write_scope.split(public, "home", "imaging/go", {"imaging/index.xml": "x", "index.html": "y"}, LANGS)
        self.assertEqual(sorted(write), ["ai-agents/index.html", "de/404.html", "de/index.html", "imaging/index.html",
                                         "index.html"])

    def test_audit_allows_only_written_keys_and_the_marker(self):
        changed = audit.changes({"a": "1", "b": "1", "c": "1"}, {"a": "1", "b": "2", "d": "1",
                                                                  "_deploy-incomplete/x/y": "1"})
        self.assertEqual(changed, {"b", "c", "d", "_deploy-incomplete/x/y"})
        self.assertEqual([k for k in sorted(changed) if not write_scope.allowed_change(k, {"b", "d"}, "x/y")], ["c"])


class Snapshot(Temp):
    def test_publish_keeps_headers_and_restore_is_byte_exact(self):
        old = gzip.compress(b"old home", mtime=0)
        store, client = store_with()
        client.add("index.html", old, ContentEncoding="gzip", Metadata={"md5chksum": "x"})
        changed = snapshot.publish(store, {"index.html": b"new home"}, {"index.html": "e"}, {}, self.dir)
        self.assertEqual(changed, ["index.html"])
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
            snapshot.publish(store, {"a.txt": b"new"}, {}, {"a.txt": "stale-etag"}, self.dir)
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
            snapshot.publish(store, {"a.txt": b"A", "b.txt": b"B"}, {}, {}, self.dir)
        self.assertEqual((client.objects["a.txt"][0], client.objects["b.txt"][0]), (b"a", b"b"))


def url(path, date="2026-01-01", alternates=()):
    links = "".join(f'<xhtml:link rel="alternate" hreflang="x" href="{BASE}/{a}"/>' for a in alternates)
    return f"<url><loc>{BASE}/{path}</loc><lastmod>{date}</lastmod>{links}</url>"


def urlset(*entries):
    return '<?xml version="1.0"?><urlset xmlns="x">' + "".join(entries) + "</urlset>"


def exists_in(*paths):
    keys = {p + "index.html" for p in paths}
    return keys.__contains__


class Sitemap(Temp):
    LIVE = urlset(url("imaging/", "old"), url("imaging/net/", "old"), url("gone/", "old"))
    FRESH = urlset(url("imaging/", "new"), url("imaging/go/", "new", ["de/imaging/go/"]), url("imaging/net/", "new"),
                   url("diagram/net/", "new"))

    def merge(self, exists=exists_in("imaging/", "imaging/go/", "imaging/net/")):
        return sitemap_merge.merge(self.LIVE, self.FRESH, "en", "imaging/go", exists)

    def content(self):
        return tree(self.dir, {"en/imaging/_index.md": "---\n---\n", "en/imaging/go/_index.md": "---\n---\n",
                               "en/imaging/net/_index.md": "---\n---\n", "en/imaging/net/Old.md": "---\ndraft: true\n---\n",
                               "en/diagram/net/_index.md": "---\n---\n"})

    def test_only_the_shard_and_its_family_change(self):
        text, report = self.merge()
        self.assertEqual(text, urlset(url("imaging/", "new"), url("imaging/go/", "new"), url("imaging/net/", "old")))
        self.assertEqual(report["removed_outside"], [f"{BASE}/gone/"])
        self.assertEqual(report["added_outside"], [])

    def test_merging_nothing_is_byte_identical(self):
        text, _ = sitemap_merge.merge(self.LIVE, self.LIVE, "en", "imaging/go",
                                      exists_in("imaging/", "imaging/net/", "gone/"))
        self.assertEqual(text, self.LIVE)

    def test_complete_passes_and_a_missing_or_extra_entry_fails(self):
        exists = exists_in("imaging/", "imaging/go/", "imaging/net/")
        text, report = self.merge(exists)
        counts = sitemap_merge.verify("en", "production", text, self.content(), "imaging/go", exists, report,
                                      {"imaging/go"})
        self.assertEqual((counts["listed"], counts["in_content_not_deployed"]), (3, 2))  # diagram, diagram/net
        for broken in (text.replace(url("imaging/net/", "old"), ""),
                       text.replace("</urlset>", url("nowhere/") + "</urlset>")):
            with self.assertRaises(Stop):
                sitemap_merge.verify("en", "production", broken, self.content(), "imaging/go", exists, report, set())

    def test_expected_pages_follow_the_content_rules(self):
        content = tree(self.dir, {"de/imaging/go/Image Probe.md": "---\n---\n",
                                  "de/imaging/go/Value.md": "---\n_build:\n  list: never\n---\n"})
        self.assertEqual(sitemap_merge.expected_keys(content, "de"),
                         {"de/imaging/index.html", "de/imaging/go/index.html", "de/imaging/go/image-probe/index.html"})

    def test_index_changes_dates_only_for_changed_languages(self):
        def index(date):
            return "".join(f"<sitemap><loc>{BASE}/{l}/sitemap.xml</loc><lastmod>{date}</lastmod></sitemap>" for l in LANGS)
        merged = sitemap_merge.merge_index(index("1"), index("2"), ["de"], LANGS)
        self.assertEqual(merged.count("<lastmod>2</lastmod>"), 1)
        self.assertIn(f"{BASE}/en/sitemap.xml</loc><lastmod>1<", merged)


def block(path, body="text"):
    return f"# T\nURL: {BASE}/{path}\n{body}"


def bullet(path, text="d"):
    return f"- [T]({BASE}/{path}llms.txt): {text}"


class Llms(Temp):
    KNOWN = {"imaging/go", "imaging/net", "imaging/typescript", "diagram/net"}

    def pub(self, platforms=("imaging/go", "imaging/net")):
        return llms_merge.Published(set(platforms), self.KNOWN, "imaging/go", "production")

    def test_full_text_changes_only_the_shard(self):
        home = block("", f"## Related Topics\n- [F]({BASE}/diagram/): d\n  - Platforms: [N]({BASE}/diagram/net/)\n"
                         f"- [F]({BASE}/imaging/): i\n  - Platforms: [N]({BASE}/imaging/net/), [T]({BASE}/imaging/typescript/)")
        live = llms_merge.SEPARATOR.join([home, block("diagram/net/x"), block("imaging/", "f"),
                                          block("imaging/net/", "live text"), block("imaging/typescript/")])
        new = llms_merge.SEPARATOR.join([home, block("diagram/net/x"), block("imaging/", "f"), block("imaging/go/"),
                                         block("imaging/go/probe"), block("imaging/net/", "newer text"),
                                         block("imaging/typescript/")])
        merged = llms_merge.merge_full(live, new, self.pub())
        llms_merge.check(live, merged, self.pub())
        self.assertEqual([u for u, _ in llms_merge.split_full(merged, "production")],
                         [f"{BASE}/{p}" for p in ("", "imaging/", "imaging/go/", "imaging/go/probe", "imaging/net/")])
        self.assertIn("live text", merged)
        self.assertNotIn("diagram", merged)
        self.assertNotIn("typescript", merged)

    def test_round_trip_failure_stops(self):
        with self.assertRaises(Stop):
            llms_merge.split_full("junk\n" + block("a/"), "production")

    def test_root_and_family_indexes(self):
        def root(*sections):
            return "\n\n## ".join(["# Site", "Notes\n- n"] + [f"{n}\n" + "\n".join(b) for n, b in sections])
        live = root(("Aspose.Diagram", [bullet("diagram/"), bullet("diagram/net/")]),
                    ("Aspose.Imaging", [bullet("imaging/"), bullet("imaging/net/", "live")]))
        new = root(("Aspose.Imaging", [bullet("imaging/"), bullet("imaging/go/"), bullet("imaging/net/", "newer")]))
        merged = llms_merge.merge_root(live, new, self.pub())
        self.assertEqual(merged, root(("Aspose.Imaging",
                                       [bullet("imaging/"), bullet("imaging/go/"), bullet("imaging/net/", "live")])))
        family = f"# F\n\n## Products\n{bullet('imaging/net/', 'live')}\n{bullet('imaging/typescript/')}\n\n## Pages\n- p"
        result = llms_merge.merge_family(
            family, f"# F\n\n## Products\n{bullet('imaging/go/')}\n\n## Pages\n- p", self.pub())
        self.assertEqual(result, f"# F\n\n## Products\n{bullet('imaging/go/')}\n{bullet('imaging/net/', 'live')}"
                                 "\n\n## Pages\n- p")

    def test_manifest(self):
        live = json.dumps({"build": {}, "files": ["diagram/net/a.md", "imaging/net/a.md", "llms.txt"]})
        new = json.dumps({"files": ["imaging/go/a.md", "imaging/net/b.md"]})
        merged = json.loads(llms_merge.merge_manifest(live, new, self.pub(), "abc"))
        self.assertEqual(merged["files"], ["imaging/go/a.md", "imaging/net/a.md", "llms.txt"])
        self.assertEqual(merged["shards"], {"imaging/go": "abc"})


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


class EndToEnd(Temp):
    """The steps in workflow order on a two-shard site: imaging/net is live, imaging/go is being added."""

    CONFIG = 'disableLanguages = []\n[languages.en]\nweight = 1\n[languages.de]\nweight = 2\n'
    HOME = '<a href="/imaging/">i</a><a href="/imaging/net/">n</a>'
    NEW_HOME = HOME + '<a href="/imaging/go/">g</a>'

    def setUp(self):
        super().setUp()
        import os
        previous = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, previous)
        content = "content/reference.aspose.org/en/"
        tree(self.dir, {"configs/reference.aspose.org.toml": self.CONFIG,
                        content + "_index.md": "---\n---\n", content + "imaging/_index.md": "---\n---\n",
                        content + "imaging/go/_index.md": "---\n---\n", content + "imaging/net/_index.md": "---\n---\n"})
        de = "content/reference.aspose.org/de/"
        tree(self.dir, {de + "_index.md": "---\n---\n"})
        self.live_map = {"en": urlset(url("imaging/", "old"), url("imaging/net/", "old")),
                         "de": urlset(url("de/", "old"))}
        english = urlset(url("imaging/", "old"), url("imaging/net/", "old"), url("", "old"))
        self.live_map["en"] = english
        index = "".join(f"<sitemap><loc>{BASE}/{l}/sitemap.xml</loc><lastmod>1</lastmod></sitemap>" for l in LANGS)
        net_line, home_block = bullet("imaging/net/"), block("", f"- [F]({BASE}/imaging/): i")
        self.full = llms_merge.SEPARATOR.join([home_block, block("imaging/", "f"), block("imaging/net/")])
        self.live = {
            "index.html": self.HOME, "de/index.html": "de", "imaging/index.html": "f", "imaging/net/index.html": "n",
            "llms.txt": "\n\n## ".join(["# Site", "Aspose.Imaging\n" + bullet("imaging/") + "\n" + net_line]),
            "llms-full.txt": self.full, "imaging/llms.txt": f"# F\n\n## Products\n{net_line}\n\n## Pages\n- p",
            "imaging/net/llms.txt": "x", "imaging.md": "m", "index.md": "m", "ai-agents.md": "a",
            "llms-manifest.json": json.dumps({"files": ["llms.txt"]}),
            "en/sitemap.xml": self.live_map["en"], "de/sitemap.xml": self.live_map["de"],
            "sitemap.xml": f'<sitemapindex>{index}</sitemapindex>', "media/logo.png": "logo"}
        self.store, self.client = store_with()
        for key, body in self.live.items():
            self.client.add(key, body)
        self.client.list_objects_v2 = self.listing

    def listing(self, Bucket, Prefix, Delimiter="", **_):
        return {"Contents": [{"Key": k, "ETag": f'"{len(d)}-{hash(d)}"'} for k, (d, _) in self.client.objects.items()]}

    def step(self, name, publish):
        arguments = [name, "--environment", "production", "--shard", "imaging/go", "--state", "state"]
        self.assertEqual(cli.main(arguments + (["--publish"] if publish else []), self.store), 0, name)

    def build(self, files):
        import shutil
        shutil.rmtree("public", ignore_errors=True)
        tree(Path("public"), files)

    def run_all(self, publish):
        llms_out = "llms-output/reference.aspose.org/"
        net_line, go_line = bullet("imaging/net/"), bullet("imaging/go/")
        tree(self.dir, {llms_out + "imaging/go/llms.txt": "g", llms_out + "imaging/go.md": "g",
                        llms_out + "imaging/llms.txt": f"# F\n\n## Products\n{go_line}\n{net_line}\n\n## Pages\n- p",
                        llms_out + "imaging.md": "m", llms_out + "index.md": "m",
                        llms_out + "llms.txt": "\n\n## ".join(
                            ["# Site", "Aspose.Imaging\n" + bullet("imaging/") + "\n" + go_line + "\n" + net_line]),
                        llms_out + "llms-full.txt": llms_merge.SEPARATOR.join(
                            [block("", f"- [F]({BASE}/imaging/): i"), block("imaging/", "f"), block("imaging/go/"),
                             block("imaging/net/")]),
                        llms_out + "llms-manifest.json": json.dumps({"files": ["imaging/go/llms.txt"]})})
        self.step("resolve", publish)
        self.step("prune", publish)
        self.build({"imaging/go/index.html": "go", "media/logo.png": "newer logo"})
        self.step("shard-prepare", publish)
        self.step("marker", publish)
        if publish:     # stands in for hugo deploy
            for path in Path("public").rglob("*"):
                if path.is_file():
                    self.client.add(path.relative_to("public").as_posix(), path.read_bytes())
        self.step("shard-verify", publish)
        self.step("prune", publish)
        self.build({"index.html": self.NEW_HOME, "de/index.html": "de", "imaging/index.html": "family"})
        self.step("home", publish)
        self.build({"en/sitemap.xml": urlset(url("imaging/", "new"), url("imaging/go/", "new"),
                                             url("imaging/net/", "new"), url("", "new")),
                    "de/sitemap.xml": self.live_map["de"], "sitemap.xml": self.live["sitemap.xml"]})
        self.step("sitemap", publish)
        self.step("llms", publish)
        self.step("audit", publish)

    def test_dry_run_writes_nothing_and_publish_then_restore(self):
        from unittest import mock
        before = dict(self.client.objects)
        with mock.patch.object(cli, "check_urls"), mock.patch.object(purge, "purge") as purged:
            self.run_all(publish=False)
            self.assertEqual(self.client.objects, before)
            purged.assert_not_called()
            self.assertIn(b"/imaging/go/", Path("state/candidates/index.html").read_bytes())

            import shutil
            shutil.rmtree("state")
            self.setUpContent()
            self.run_all(publish=True)
            objects = {k: v[0] for k, v in self.client.objects.items()}
            self.assertIn(b"/imaging/go/", objects["index.html"])
            self.assertIn(b"imaging/go/", objects["en/sitemap.xml"])
            self.assertIn(b"imaging/go/", objects["llms-full.txt"])
            self.assertEqual(objects["media/logo.png"], b"logo")
            self.assertEqual(objects["_deploy-incomplete/imaging/go"], b"complete")
            self.assertEqual(cli.main(["restore", "--environment", "production", "--state", "state"], self.store), 0)
            for key in ("index.html", "en/sitemap.xml", "llms.txt", "llms-full.txt", "imaging/index.html"):
                self.assertEqual(self.client.objects[key][0], before[key][0], key)

    def setUpContent(self):
        """prune() deletes from the checked-out tree; a new run starts from a fresh checkout."""
        tree(self.dir, {"content/reference.aspose.org/en/imaging/net/_index.md": "---\n---\n"})


if __name__ == "__main__":
    unittest.main()
