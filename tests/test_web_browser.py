"""Checks for the browser panel's sandboxed compatibility fetcher."""

import unittest

import sepian_web_browser as browser


class CompatHtmlTest(unittest.TestCase):
    def test_injects_base_and_link_router(self):
        out = browser.inject_compat(
            "<html><head><title>x</title></head><body>Hello</body></html>",
            "https://example.com/a",
        )
        self.assertIn('<base href="https://example.com/a">', out)
        self.assertIn("sepian-web-open", out)
        self.assertIn("<title>x</title>", out)

    def test_removes_target_base_csp_and_refresh(self):
        out = browser.inject_compat(
            '<html><head><base href="https://wrong.example/">'
            '<meta http-equiv="Content-Security-Policy" content="default-src none">'
            '<meta http-equiv="refresh" content="0;url=https://wrong.example/">'
            "</head><body></body></html>",
            "https://good.example/",
        )
        self.assertNotIn("wrong.example", out)
        self.assertIn('<base href="https://good.example/">', out)
        self.assertNotIn("Content-Security-Policy", out)
        self.assertNotIn("refresh", out)

    def test_text_document_escapes_markup(self):
        out = browser.text_document("<script>x</script>", "https://example.com/")
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", out)
        self.assertNotIn("<script>x</script>", out)


class PublicTargetTest(unittest.IsolatedAsyncioTestCase):
    async def test_blocks_loopback(self):
        with self.assertRaises(browser.BrowseError):
            await browser.ensure_public("http://127.0.0.1/")

    async def test_blocks_localhost_name(self):
        with self.assertRaises(browser.BrowseError):
            await browser.ensure_public("http://localhost/")

    async def test_blocks_non_http(self):
        with self.assertRaises(browser.BrowseError):
            await browser.ensure_public("file:///etc/passwd")

    async def test_blocks_embedded_credentials(self):
        with self.assertRaises(browser.BrowseError):
            await browser.ensure_public("https://user:pass@example.com/")


if __name__ == "__main__":
    unittest.main()
