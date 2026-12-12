"""
S5 (Eren Görkem Çolak, 7 Dec): light / dark theme switch of the Streamlit UI.
Streamlit's own theme followed the computer (light) under app.py's dark CSS, so metric labels, the upload box and
sidebar captions were dark grey on dark blue. Both modes now share one palette; these tests keep its text readable
(WCAG AA, 4.5:1) and check the parts that do not need a browser. No network, no Ollama.
"""

import os
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from master_agent_projesi import theme


def luminance(hex_color):
    channels = []
    for i in (0, 2, 4):
        c = int(hex_color.lstrip("#")[i:i + 2], 16) / 255
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = channels
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


class TestPalettes(unittest.TestCase):

    def test_text_is_readable_on_every_surface_in_both_modes(self):
        for mode, pal in theme.PALETTES.items():
            for surface in ("bg", "bg-2", "card", "card-2"):
                for ink in ("text", "text-2", "muted", "faint", "primary", "warn", "bad", "chip-ink"):
                    ratio = contrast(pal[ink], pal[surface])
                    self.assertGreaterEqual(ratio, 4.5, f"{mode}: {ink} on {surface} = {ratio:.2f}")

    def test_light_mode_darkens_every_inline_status_colour(self):
        white = theme.PALETTES[theme.LIGHT]["card"]
        for dark, light in theme.LIGHT_INK.items():
            self.assertGreaterEqual(contrast(light, white), 4.5, f"{dark} -> {light}")
            self.assertLess(contrast(dark, white), contrast(light, white))

    def test_streamlit_options_match_the_css_palette(self):
        for mode in (theme.DARK, theme.LIGHT):
            pal, opts = theme.PALETTES[mode], theme.STREAMLIT_OPTIONS[mode]
            self.assertEqual(opts["theme.base"], mode)
            self.assertEqual(opts["theme.backgroundColor"], pal["bg"])
            self.assertEqual(opts["theme.textColor"], pal["text"])


class TestThemeHelpers(unittest.TestCase):

    def test_mode_from_the_address_bar(self):
        self.assertEqual(theme.normalize("acik"), theme.LIGHT)
        self.assertEqual(theme.normalize("light"), theme.LIGHT)
        for value in (None, "", "koyu", "dark", "x"):
            self.assertEqual(theme.normalize(value), theme.DARK)

    def test_css_variables_carry_the_palette(self):
        css = theme.css_variables(theme.LIGHT)
        self.assertIn("--bg: #F4F6FB;", css)
        self.assertIn("--cx: color-mix(", css)
        self.assertIn("--acc-k: 58%;", css)
        self.assertIn("--acc-k: 100%;", theme.css_variables(theme.DARK))

    def test_overrides_match_the_style_react_writes(self):
        """Streamlit's markdown goes through React: style="color:#9CA3AF" reaches the page as "color: rgb(...)"."""
        css = theme.light_overrides()
        self.assertIn('[style^="color: rgb(156, 163, 175)"]', css)
        self.assertIn('[style*="; color: rgb(156, 163, 175)"]', css)
        self.assertIn('[style^="color:#9CA3AF"]', css)
        self.assertNotIn('[style*="color: rgb(156, 163, 175)"]', css)  # would also hit background-color
        self.assertTrue(re.search(r"#4B5563 !important", css))

    def test_ink_darkens_accents_only_in_light_mode(self):
        self.assertEqual(theme.ink("#FBBF24", theme.DARK), "#FBBF24")
        self.assertEqual(theme.ink("#FBBF24", theme.LIGHT), "#B45309")
        self.assertEqual(theme.ink("#FFFFFF", theme.LIGHT), "#949494")  # unknown colour: 58 % towards black
        self.assertEqual(theme.ink("not-a-colour", theme.LIGHT), "not-a-colour")

    def test_streamlit_theme_is_set_once(self):
        from streamlit import config
        keys = theme.STREAMLIT_OPTIONS[theme.LIGHT]
        saved = {k: config.get_option(k) for k in keys}
        try:
            self.assertTrue(theme.apply_streamlit_theme(theme.LIGHT) or
                            all(config.get_option(k) == v for k, v in keys.items()))
            self.assertFalse(theme.apply_streamlit_theme(theme.LIGHT))  # no second rerun
            self.assertEqual(config.get_option("theme.base"), "light")
            self.assertTrue(theme.apply_streamlit_theme(theme.DARK))
            self.assertEqual(config.get_option("theme.base"), "dark")
        finally:
            for k, v in saved.items():
                config.set_option(k, v, where_defined="tests/test_ui_theme.py")


class TestAppSwitch(unittest.TestCase):

    def test_the_page_starts_dark_and_the_switch_turns_it_light(self):
        from streamlit.testing.v1 import AppTest
        env = {k: "" for k in ("BACKEND_AGENT_URL", "DATABASE_AGENT_URL", "FRONTEND_AGENT_URL", "TESTING_AGENT_URL",
                               "INTEGRATION_AGENT_URL")}
        app = os.path.join(os.path.dirname(__file__), "..", "master_agent_projesi", "app.py")
        with patch.dict(os.environ, env), patch("urllib.request.urlopen", side_effect=OSError("offline")):
            at = AppTest.from_file(app, default_timeout=60).run()
            self.assertFalse(at.exception)
            switch = at.toggle(key="theme_switch")
            self.assertTrue(switch.value)
            self.assertIn("--bg: #0B0F19;", "".join(m.value for m in at.markdown))
            switch.set_value(False).run()
            self.assertFalse(at.exception)
            self.assertEqual(at.session_state["ui_theme"], theme.LIGHT)
            self.assertIn("--bg: #F4F6FB;", "".join(m.value for m in at.markdown))
            self.assertIn(at.query_params.get("tema"), ("acik", ["acik"]))  # list or str by Streamlit version


if __name__ == "__main__":
    unittest.main()
