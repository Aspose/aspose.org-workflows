"""
The release ledger and composer of reference.aspose.org (scripts/reference_shard), with a fake bucket.

Run from repo root:
    python -m pytest tests/test_reference_ledger.py -v
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from reference_shard import compose, fragments, ledger, llms_merge, sitemap_merge  # noqa: E402
from reference_shard.common import Stop  # noqa: E402
from test_reference_shard import Error, store_with  # noqa: E402

ENV = "production"
BASE = "https://reference.aspose.org"
KNOWN = {"imaging/net", "imaging/go", "diagram/net"}
FRAME = ['<?xml version="1.0"?><urlset>', "</urlset>\n"]


def url(path, lang="en"):
    return f"{BASE}/{'' if lang == 'en' else lang + '/'}{path}"


def entry(path, lang="en", date="2026-12-01T00:00:00+05:00"):
    other = "de" if lang == "en" else "en"
    return (f"<url><loc>{url(path, lang)}</loc><lastmod>{date}</lastmod>"
            f'<xhtml:link rel="alternate" hreflang="{other}" href="{url(path, other)}"/></url>')


def bullet(title, path, text="about"):
    return f"- [{title}]({BASE}/{path}): {text}"


def block(path, body="text"):
    return f"# {path or 'Home'}\nURL: {BASE}/{path}\n{body}"


def live():
    paths = ["", "imaging/", "imaging/net/", "imaging/net/a/", "imaging/go/", "diagram/", "diagram/net/"]
    sitemaps = {lang: FRAME[0] + "".join(entry(p, lang) for p in sorted(paths)) + FRAME[1] for lang in ("en", "de")}
    sitemaps[""] = ("<sitemapindex>" + "".join(
        f"<sitemap><loc>{BASE}/{lang}/sitemap.xml</loc><lastmod>2020-01-01T00:00:00+05:00</lastmod></sitemap>"
        for lang in ("en", "de")) + "</sitemapindex>")
    root = "\n".join([
        "# Reference", "", "## Aspose.Diagram",
        bullet("Diagram", "diagram/llms.txt"), bullet("Diagram .NET", "diagram/net/llms.txt"), "",
        "## Aspose.Imaging",
        bullet("Imaging", "imaging/llms.txt"), bullet("Imaging Go", "imaging/go/llms.txt"),
        bullet("Imaging .NET", "imaging/net/llms.txt"), ""])
    llms = {
        "llms.txt": root,
        "llms-full.txt": llms_merge.SEPARATOR.join(
            [block("", "home"), block("diagram/"), block("diagram/net"), block("imaging/"), block("imaging/go"),
             block("imaging/net"), block("imaging/net/a")]),
        "llms-manifest.json": json.dumps({"complete": True, "files": [
            "diagram.md", "diagram/net.md", "imaging.md", "imaging/go.md", "imaging/net.md", "imaging/net/A.md"]}),
        "imaging/llms.txt": "\n".join(["# Imaging", "", "## Products", bullet("Go", "imaging/go/llms.txt"),
                                       bullet("Net", "imaging/net/llms.txt")]),
        "diagram/llms.txt": "\n".join(["# Diagram", "", "## Products", bullet("Net", "diagram/net/llms.txt")]),
    }
    return sitemaps, llms


def parts(*published):
    site, shards = fragments.extract(*live(), KNOWN, ENV)
    return site, {s: shards[s] for s in published}


def locs(text):
    return [u[len(BASE) + 1:] for u in sitemap_merge.parse(text, "x")[1]]


class ComposeTests(unittest.TestCase):
    def test_everything_published_gives_back_the_live_entries(self):
        sitemaps, llms = live()
        out = compose.compose(*parts(*KNOWN), ENV)
        for lang in ("en", "de"):
            self.assertEqual(sitemap_merge.parse(out[f"{lang}/sitemap.xml"], lang)[1],
                             sitemap_merge.parse(sitemaps[lang], lang)[1])
        for name in ("llms.txt", "llms-full.txt", "imaging/llms.txt"):
            self.assertEqual(out[name], llms[name], name)

    def test_only_published_shards_and_families_appear(self):
        out = compose.compose(*parts("imaging/net"), ENV)
        self.assertEqual(locs(out["en/sitemap.xml"]), ["", "imaging/", "imaging/net/", "imaging/net/a/"])
        for name, text in out.items():
            self.assertNotRegex(text, r"imaging/go|diagram", name)
        self.assertNotIn("diagram/llms.txt", out)

    def test_same_records_give_the_same_bytes_in_any_order(self):
        site, shards = parts("imaging/net", "imaging/go")
        backwards = dict(reversed(list(shards.items())))
        self.assertEqual(compose.compose(site, shards, ENV), compose.compose(site, backwards, ENV))

    def test_a_shard_line_replaces_the_template_line(self):
        site, shards = parts("imaging/net")
        target = f"{BASE}/imaging/net/llms.txt"
        shards["imaging/net"]["lines"]["llms.txt"][target] = bullet("Imaging .NET", "imaging/net/llms.txt", "new words")
        self.assertIn("new words", compose.compose(site, shards, ENV)["llms.txt"])

    def test_translation_links_to_unlisted_pages_are_dropped(self):
        site, shards = parts("imaging/net")
        del shards["imaging/net"]["sitemap"]["de"]
        out = compose.compose(site, shards, ENV)
        self.assertNotIn(f'href="{BASE}/de/imaging/net/"', out["en/sitemap.xml"])

    def test_index_date_is_the_newest_entry(self):
        site, shards = parts("imaging/net")
        shards["imaging/net"]["sitemap"]["en"][url("imaging/net/")] = entry("imaging/net/",
                                                                            date="2027-01-02T00:00:00+05:00")
        index = compose.compose(site, shards, ENV)["sitemap.xml"]
        self.assertIn("en/sitemap.xml</loc><lastmod>2027-01-02", index)
        self.assertIn("de/sitemap.xml</loc><lastmod>2026-12-01", index)

    def test_a_record_for_an_unknown_shard_stops(self):
        site, shards = parts("imaging/net")
        shards["imaging/cobol"] = fragments.shard_record()
        with self.assertRaises(Stop):
            compose.compose(site, shards, ENV)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.store, self.client = store_with()
        self.ledger = ledger.Ledger(self.store)
        self.site, self.shards = parts("imaging/net", "imaging/go")

    def release(self, shard):
        return {"release": self.ledger.put(shard, self.shards[shard]), "commit": "abc"}

    def publish(self, shard):
        return self.ledger.commit(self.ledger.state(), self.ledger.put(ledger.SITE, self.site),
                                  {shard: self.release(shard)})

    def test_publishing_adds_to_what_is_there(self):
        self.publish("imaging/net")
        state = self.publish("imaging/go")
        self.assertEqual(sorted(state["shards"]), ["imaging/go", "imaging/net"])
        self.assertEqual(sorted(self.ledger.records(state)[1]), ["imaging/go", "imaging/net"])

    def test_publishing_the_same_again_writes_nothing(self):
        first = self.publish("imaging/net")
        objects = dict(self.client.objects)
        self.assertEqual(self.publish("imaging/net"), first)
        self.assertEqual(self.client.objects, objects)

    def test_a_run_built_from_an_old_state_cannot_commit(self):
        self.publish("imaging/net")
        stale = self.ledger.state()
        self.publish("imaging/go")
        with self.assertRaises(Stop):
            self.ledger.commit(stale, shards={"imaging/net": self.release("imaging/net")})

    def test_rollback_names_every_shard_it_takes_away(self):
        self.publish("imaging/net")
        self.publish("imaging/go")
        state, changed = self.ledger.rollback(1)
        self.assertEqual((state["number"], sorted(state["shards"]), changed), (3, ["imaging/net"], ["imaging/go"]))

    def test_a_damaged_or_missing_record_stops(self):
        state = self.publish("imaging/net")
        key = ledger.release_key("imaging/net", state["shards"]["imaging/net"]["release"])
        self.client.add(key, __import__("gzip").compress(b"{}"))
        with self.assertRaises(Stop):
            self.ledger.records(state)
        del self.client.objects[key]
        with self.assertRaises(Stop):
            self.ledger.records(state)

    def test_a_download_that_breaks_halfway_is_tried_again(self):
        self.client.add("a.txt", "whole")
        real, calls = self.client.get_object, []

        def breaks_once(**call):
            calls.append(1)
            if len(calls) == 1:
                class Broken:
                    def read(self):
                        error = ConnectionError("IncompleteRead")
                        error.response = None       # what botocore's streaming error carries
                        raise error
                return {"Body": Broken()}
            return real(**call)

        self.client.get_object = breaks_once
        store_module = sys.modules[type(self.store).__module__]
        sleep, store_module.time.sleep = store_module.time.sleep, lambda _: None
        try:
            self.assertEqual(self.store.get("a.txt"), b"whole")
        finally:
            store_module.time.sleep = sleep

    def test_an_unreadable_ledger_is_not_an_empty_one(self):
        self.publish("imaging/net")
        self.client.broken = "500"
        store_module = sys.modules[type(self.store).__module__]
        sleep, store_module.time.sleep = store_module.time.sleep, lambda _: None
        try:
            with self.assertRaises(Stop):
                self.ledger.state()
        finally:
            store_module.time.sleep = sleep


if __name__ == "__main__":
    unittest.main()
