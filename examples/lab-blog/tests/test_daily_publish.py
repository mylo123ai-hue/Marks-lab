import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import daily_publish as publisher


def payload(day="2026-03-29", *, title="Daily journal", paragraph="A verified improvement was completed.",
            status="VERIFIED", description="A completed project change was checked."):
    return {
        "date": day,
        "timezone": "Europe/London",
        "title": title,
        "summary": "A short public summary.",
        "sections": [{
            "title": "Completed work",
            "paragraphs": [paragraph],
            "evidence_refs": [{
                "source_class": "PROJECT_SYNC",
                "status": status,
                "description": description,
            }],
        }],
    }


class DailyPublisherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        shutil.copytree(ROOT / "site", self.root / "site")
        (self.root / "dist").mkdir()
        (self.root / "dist" / "sentinel.txt").write_text("previous build\n")

    def tearDown(self):
        self.temp.cleanup()

    def snapshot(self):
        paths = [self.root / "site" / "index.html", self.root / "dist" / "sentinel.txt"]
        post_files = list((self.root / "site" / "posts").glob("*-daily-lab-journal.html"))
        return {str(p.relative_to(self.root)): p.read_bytes() for p in paths if p.exists()}, [p.name for p in post_files]

    def test_meaningful_post_updates_source_and_build(self):
        result = publisher.publish(payload(), root=self.root)
        self.assertEqual(result["status"], "PUBLISHED")
        slug = "2026-03-29-daily-lab-journal.html"
        source = (self.root / "site" / "posts" / slug).read_text()
        index = (self.root / "site" / "index.html").read_text()
        built = (self.root / "dist" / "posts" / slug).read_text()
        self.assertIn("<time datetime=\"2026-03-29\">2026-03-29</time>", source)
        self.assertEqual(source, built)
        self.assertEqual(index.count(f'href="posts/{slug}"'), 1)
        self.assertTrue((self.root / "dist" / "index.html").is_file())
        self.assertNotIn("PROJECT_SYNC", source)

    def test_quiet_day_is_successful_noop(self):
        quiet = payload()
        quiet["sections"] = []
        before = self.snapshot()
        result = publisher.publish(quiet, root=self.root)
        self.assertEqual(result, {"status": "QUIET", "date": "2026-03-29", "changed": False})
        self.assertEqual(self.snapshot(), before)

    def test_same_date_retry_updates_one_card(self):
        publisher.publish(payload(title="First title"), root=self.root)
        publisher.publish(payload(title="Updated title"), root=self.root)
        index = (self.root / "site" / "index.html").read_text()
        slug = "posts/2026-03-29-daily-lab-journal.html"
        self.assertEqual(index.count(f'href="{slug}"'), 1)
        self.assertEqual(index.count('data-daily-journal="2026-03-29"'), 1)
        self.assertIn("Updated title", index)
        self.assertNotIn("First title", index)

    def test_invalid_or_unverified_evidence_is_rejected_without_changes(self):
        for status in ("IN_PROGRESS", "", None):
            item = payload(status=status)
            before = self.snapshot()
            with self.subTest(status=status), self.assertRaises(publisher.PublishError):
                publisher.publish(item, root=self.root)
            self.assertEqual(self.snapshot(), before)
        incomplete = payload()
        incomplete["sections"][0]["evidence_refs"][0].pop("description")
        with self.assertRaises(publisher.PublishError):
            publisher.publish(incomplete, root=self.root)

    def test_escaping_private_material_and_fail_closed_filters(self):
        safe = payload(title="Safety & review", paragraph="Checked <unsafe> & kept safe")
        # Markup delimiters are rejected by the allowlist rather than rendered.
        before = self.snapshot()
        with self.assertRaises(publisher.PublishError):
            publisher.publish(safe, root=self.root)
        self.assertEqual(self.snapshot(), before)
        escaped = payload(title="Safety & review", paragraph="Checked & kept safe")
        escaped["sections"][0]["evidence_refs"][0]["description"] = "Reviewed & verified safely."
        publisher.publish(escaped, root=self.root)
        page = (self.root / "site" / "posts" / "2026-03-29-daily-lab-journal.html").read_text()
        self.assertIn("Safety &amp; review", page)
        self.assertIn("Checked &amp; kept safe", page)

        for unsafe in ("Bearer abcdefghijk", "See https://example.com/path", "Private task abcde12345",
                       "Read /var/log/service.log", "Password: abcdef", "Connect to 127.0.0.1:8080",
                       "Opaquecredentialmaterial1234567890"):
            fresh = tempfile.TemporaryDirectory()
            root = Path(fresh.name)
            shutil.copytree(ROOT / "site", root / "site")
            (root / "dist").mkdir()
            (root / "dist" / "old.txt").write_text("old")
            before_index = (root / "site" / "index.html").read_bytes()
            item = payload(paragraph=unsafe)
            with self.subTest(unsafe=unsafe), self.assertRaises(publisher.PublishError):
                publisher.publish(item, root=root)
            self.assertEqual((root / "site" / "index.html").read_bytes(), before_index)
            self.assertFalse(list((root / "site" / "posts").glob("*-daily-lab-journal.html")))
            self.assertEqual((root / "dist" / "old.txt").read_text(), "old")
            fresh.cleanup()

    def test_london_dates_use_supplied_local_day_for_slug(self):
        for day in ("2026-03-29", "2026-10-25"):
            with self.subTest(day=day):
                item = payload(day)
                result = publisher.publish(item, root=self.root)
                self.assertEqual(result["post"], f"site/posts/{day}-daily-lab-journal.html")
                self.assertTrue((self.root / "site" / "posts" / f"{day}-daily-lab-journal.html").is_file())

    def test_partial_commit_failure_restores_source_index_and_build(self):
        index_before = (self.root / "site" / "index.html").read_bytes()
        dist_before = (self.root / "dist" / "sentinel.txt").read_bytes()
        real_replace = publisher._replace
        calls = 0

        def fail_once(source, target):
            nonlocal calls
            calls += 1
            if calls == 5:
                raise OSError("simulated staged build install failure")
            return real_replace(source, target)

        with mock.patch.object(publisher, "_replace", side_effect=fail_once):
            with self.assertRaisesRegex(OSError, "simulated"):
                publisher.publish(payload(), root=self.root)
        self.assertEqual((self.root / "site" / "index.html").read_bytes(), index_before)
        self.assertFalse((self.root / "site" / "posts" / "2026-03-29-daily-lab-journal.html").exists())
        self.assertEqual((self.root / "dist" / "sentinel.txt").read_bytes(), dist_before)

    def test_dry_run_does_not_change_files(self):
        before = self.snapshot()
        result = publisher.publish(payload(), root=self.root, dry_run=True)
        self.assertEqual(result["status"], "DRY_RUN")
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
