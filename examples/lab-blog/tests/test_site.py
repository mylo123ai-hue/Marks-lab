import re
import subprocess
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / 'dist'
EXPECTED = [
    'current-state', 'final-proofs', 'phase-3', 'phase-2', 'phase-1',
    'roles', 'sync', 'autonomy', 'capability', 'simplify', 'origin'
]

class Page(HTMLParser):
    def __init__(self):
        super().__init__(); self.links=[]; self.external=[]; self.text=[]; self.in_title=False
    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        if tag == 'a' and 'href' in attrs: self.links.append(attrs['href'])
        if tag in ('script','img','iframe','source','link'):
            for key in ('src','href'):
                value=attrs.get(key,'')
                if value: self.external.append(value)
    def handle_data(self,data): self.text.append(data)

class SiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run([sys.executable, str(ROOT/'scripts'/'build.py')], check=True, capture_output=True, text=True)
    def test_required_posts_and_newest_first_order(self):
        index=(DIST/'index.html').read_text()
        parser=Page(); parser.feed(index)
        hrefs=list(dict.fromkeys(h for h in parser.links if h.startswith('posts/')))
        self.assertEqual(hrefs, [f'posts/{slug}.html' for slug in EXPECTED])
        for slug in EXPECTED:
            self.assertTrue((DIST/'posts'/f'{slug}.html').is_file(), slug)
        all_text=' '.join((DIST/'posts'/f'{slug}.html').read_text() for slug in EXPECTED)
        for phrase in ('original goal','Design','READ_ONLY','EXECUTION','PROJECT SYNC','CODE3','Neural','Phase 1','Phase 2','Phase 3','Tailscale'):
            self.assertIn(phrase.lower(), all_text.lower())
    def test_local_links_resolve(self):
        for page in DIST.rglob('*.html'):
            parsed=Page(); parsed.feed(page.read_text())
            for href in parsed.links:
                url=urlparse(href)
                self.assertFalse(url.scheme or url.netloc, f'external link in {page}: {href}')
                if href.startswith('#') or not href: continue
                target=(page.parent / url.path).resolve()
                self.assertTrue(target.is_relative_to(DIST.resolve()), f'link escapes dist: {page} -> {href}')
                self.assertTrue(target.is_file(), f'broken link in {page}: {href}')
    def test_no_external_resource_urls(self):
        for page in DIST.rglob('*.html'):
            parser=Page(); parser.feed(page.read_text())
            for resource in parser.external:
                self.assertFalse(re.match(r'(?i)^(https?:)?//', resource), f'external resource in {page}: {resource}')
        css=(DIST/'assets'/'site.css').read_text()
        self.assertNotRegex(css, r'(?i)url\(\s*["\']?(?:https?:)?//')
        self.assertNotRegex(css, r'(?i)@import\s+["\']https?://')

if __name__ == '__main__': unittest.main(verbosity=2)
