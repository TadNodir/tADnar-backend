import unittest
from unittest import mock

from app.services import logodev


class LogoDevTests(unittest.TestCase):
    def test_extract_domain_from_url(self):
        self.assertEqual(logodev.extract_domain("https://www.apple.com/iphone"), "apple.com")
        self.assertEqual(logodev.extract_domain("http://luminovo.ai"), "luminovo.ai")

    def test_extract_domain_from_plain(self):
        self.assertEqual(logodev.extract_domain("tesla.com"), "tesla.com")
        self.assertIsNone(logodev.extract_domain("not-a-domain"))

    def test_pick_best_domain_prefers_name_match(self):
        results = [
            {"name": "Other Brand", "domain": "other.com"},
            {"name": "Chat GPT", "domain": "openai.com"},
        ]
        self.assertEqual(logodev.pick_best_domain(results, "Chat GPT"), "openai.com")

    def test_pick_best_domain_skips_bad_domains(self):
        results = [
            {"name": "Brand", "domain": "very.long.subdomain.example.company.internal"},
            {"name": "Brand", "domain": "brand.com"},
        ]
        self.assertEqual(logodev.pick_best_domain(results, "Brand"), "brand.com")

    def test_resolve_logo_prefers_domain_then_search(self):
        with mock.patch.object(logodev, "LOGODEV_PUBLISHABLE_KEY", "pk_test"):
            with mock.patch.object(logodev, "fetch_logo", return_value=True) as fetch_logo:
                path = logodev.resolve_logo("https://example.com", "Example", "https://example.com")
                self.assertIsNotNone(path)
                fetch_logo.assert_called()

    def test_resolve_logo_falls_back_to_search(self):
        with mock.patch.object(logodev, "LOGODEV_PUBLISHABLE_KEY", "pk_test"):
            with mock.patch.object(logodev, "LOGODEV_SECRET_KEY", "sk_test"):
                with mock.patch.object(logodev, "fetch_logo", return_value=False):
                    with mock.patch.object(logodev, "logodev_brand_search", return_value=[{"name": "Acme", "domain": "acme.com"}]):
                        with mock.patch.object(logodev, "pick_best_domain", return_value="acme.com"):
                            with mock.patch.object(logodev, "fetch_logo", return_value=True):
                                path = logodev.resolve_logo("Acme", "Acme", None)
                                self.assertIsNotNone(path)


if __name__ == "__main__":
    unittest.main()
