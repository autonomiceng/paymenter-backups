"""The web address that backup manifests and notices are checked against."""
import unittest

from paymenter_backups.maintenance import web_origin


class WebOriginTests(unittest.TestCase):
    def test_web_origin_preserves_ipv6_brackets_and_http_default_port(self):
        self.assertEqual(web_origin("http://[0:0:0:0:0:0:0:1]:80/base"), "http://[::1]")
        self.assertEqual(web_origin("http://example.com:443/base"), "http://example.com:443")
        self.assertEqual(web_origin("https://EXAMPLE.com:443/base"), "https://example.com")
        for url in ("https://example.com.", "https://éxample.com", "https://user@example.com", "https://example.com?query"):
            with self.subTest(url=url):
                self.assertIsNone(web_origin(url))
