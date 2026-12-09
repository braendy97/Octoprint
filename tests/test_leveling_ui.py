from html.parser import HTMLParser
import re
import unittest

from plugin.leveling.preview import ROOT, build_preview


class MarkupParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.buttons = []
        self.roles = set()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)

        if "data-role" in values:
            self.roles.add(values["data-role"])

        if tag == "button":
            self.buttons.append(values)


class UITests(unittest.TestCase):

    def setUp(self):
        self.template = (
            ROOT / "templates" / "leveling_tab.jinja2"
        ).read_text(encoding="utf-8")

        self.js = (
            ROOT / "static" / "js" / "leveling.js"
        ).read_text(encoding="utf-8")

    def test_locked_default_template(self):
        self.assertIn('data-mode="locked"', self.template)

        parser = MarkupParser()
        parser.feed(self.template)

        self.assertTrue(parser.buttons)
        self.assertTrue(all(
            "disabled" in b for b in parser.buttons
        ))

    def test_required_actions(self):
        parser = MarkupParser()
        parser.feed(self.template)

        actions = {
            b.get("data-action") for b in parser.buttons
        }

        required = {
            "start-four", "start-mesh", "previous", "next",
            "repeat", "finish-four", "z-up", "z-down",
            "confirm", "save", "activate", "deactivate",
            "show", "abort", "pla", "heat", "cool"
        }

        self.assertTrue(required.issubset(actions))

    def test_required_roles(self):
        parser = MarkupParser()
        parser.feed(self.template)

        required = {
            "bed", "current-point", "position",
            "z-position", "progress", "progress-text",
            "mesh-status", "temperature-status", "status"
        }

        self.assertTrue(required.issubset(parser.roles))

    def test_preview_profile_and_mode(self):
        html = build_preview()

        self.assertIn('data-mode="simulation"', html)
        self.assertNotIn('data-mode="locked"', html)
        self.assertIn("lv-preview-profile", html)
        self.assertIn("mega_x_knutwurst_1_6_0", html)
        self.assertIn("connect-src 'none'", html)

    def test_no_network_transport(self):
        pattern = (
            r"\bfetch\s*\(|\bXMLHttpRequest\b|"
            r"\bWebSocket\b|\bEventSource\b|"
            r"\bOctoPrint\s*\."
        )

        self.assertIsNone(re.search(pattern, self.js))
        self.assertIn(
            'root.dataset.mode !== "simulation"',
            self.js
        )


if __name__ == "__main__":
    unittest.main()
