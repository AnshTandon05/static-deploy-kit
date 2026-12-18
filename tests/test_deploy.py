import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import deploy  # noqa: E402


class Helpers(unittest.TestCase):
    def test_remote_path_is_chroot_relative(self):
        self.assertEqual(deploy.remote_path("/public_html", "a/index.html"), "/public_html/a/index.html")
        self.assertEqual(deploy.remote_path("/public_html/", "x.css"), "/public_html/x.css")

    def test_urls_for_pages_and_partials(self):
        site = "https://www.example.com/"
        self.assertEqual(deploy.urls_for(site, "index.html"), ["https://www.example.com/"])
        self.assertEqual(deploy.urls_for(site, "campaign-page/index.html"),
                         ["https://www.example.com/campaign-page/", "https://www.example.com/campaign-page"])
        self.assertEqual(deploy.urls_for(site, "partials/header.html"), ["https://www.example.com/partials/header.html"])
        self.assertEqual(deploy.urls_for(site, "assets/site.css"), ["https://www.example.com/assets/site.css"])
        self.assertEqual(deploy.urls_for(site, ".htaccess"), [])

    def test_manifest_hashes_and_skips_dotfiles(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "page").mkdir()
            (p / "page" / "index.html").write_bytes(b"<h1>hi</h1>")
            (p / ".htaccess").write_bytes(b"Options -Indexes")
            (p / ".DS_Store").write_bytes(b"junk")
            (p / ".git").mkdir()
            (p / ".git" / "config").write_bytes(b"x")
            m = dict(deploy.manifest(d))
            self.assertEqual(set(m), {"page/index.html", ".htaccess"})
            self.assertEqual(m["page/index.html"], deploy.sha256_bytes(b"<h1>hi</h1>"))

    def test_purge_batches_of_30(self):
        self.assertEqual([len(c) for c in deploy.chunks(list(range(65)))], [30, 30, 5])


if __name__ == "__main__":
    unittest.main()
