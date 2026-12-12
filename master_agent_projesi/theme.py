"""
Light / dark theme for the Streamlit UI (S5, 7 Dec).

Before this module Streamlit ran its own theme in light mode (the computer's setting) while app.py painted a dark
background: Streamlit's own text (metric labels, upload box, sidebar captions) stayed dark grey on dark blue and
could not be read. Now one palette feeds both:
- Streamlit's theme options (theme.base, colours), set at run time; Streamlit sends them at the start of every run,
  so a change needs one rerun to reach the browser;
- the CSS variables that app.py's style block uses (--bg, --card, --text, --muted, ...).
The choice is kept in the URL (?tema=acik) so a page reload keeps it.
"""

from __future__ import annotations

import re
from typing import Dict

DARK = "dark"
LIGHT = "light"
QUERY_KEY = "tema"
QUERY_LIGHT = "acik"

PALETTES: Dict[str, Dict[str, str]] = {
    DARK: {
        "bg": "#0B0F19", "bg-2": "#0A0E17", "card": "#121828", "card-2": "#0F1524", "tab-active": "#16213A",
        "border": "#232D44", "border-strong": "#2F3B58", "border-hover": "#3A4C75",
        "text": "#E8ECF4", "text-2": "#C9D2E0", "muted": "#A6B0C2", "faint": "#8A95AA",
        "primary": "#4FACFE", "chip-bg": "rgba(99,102,241,.18)", "chip-ink": "#B4BEFE",
        "warn": "#FBBF24", "bad": "#F87171",
        # accent colours (agent / status) are bright: used as they are on dark cards
        "acc-k": "100%", "acc-base": "#FFFFFF",
        "title-grad": "linear-gradient(90deg, #00F2FE, #4FACFE, #A78BFA, #00F2FE)",
        "deco": "1",
    },
    LIGHT: {
        "bg": "#F4F6FB", "bg-2": "#EDF1F8", "card": "#FFFFFF", "card-2": "#F8FAFD", "tab-active": "#E3ECFF",
        "border": "#DCE2EE", "border-strong": "#C3CCDD", "border-hover": "#94A8CF",
        "text": "#111827", "text-2": "#2F3B4F", "muted": "#4B5563", "faint": "#5B6677",
        "primary": "#1A64C8", "chip-bg": "rgba(79,70,229,.10)", "chip-ink": "#4338CA",
        "warn": "#9A4A06", "bad": "#B91C1C",
        # the same accents darkened for white cards (cyan / yellow text would be unreadable)
        "acc-k": "58%", "acc-base": "#000000",
        "title-grad": "linear-gradient(90deg, #0284C7, #2563EB, #7C3AED, #0284C7)",
        "deco": ".35",
    },
}

# Streamlit's own theme options for each mode
STREAMLIT_OPTIONS: Dict[str, Dict[str, str]] = {
    DARK: {
        "theme.base": "dark", "theme.primaryColor": "#4FACFE", "theme.backgroundColor": "#0B0F19",
        "theme.secondaryBackgroundColor": "#121828", "theme.textColor": "#E8ECF4", "theme.borderColor": "#2F3B58",
        "theme.sidebar.backgroundColor": "#0A0E17", "theme.sidebar.secondaryBackgroundColor": "#121828",
        "theme.sidebar.textColor": "#E8ECF4",
    },
    LIGHT: {
        "theme.base": "light", "theme.primaryColor": "#1A64C8", "theme.backgroundColor": "#F4F6FB",
        "theme.secondaryBackgroundColor": "#FFFFFF", "theme.textColor": "#111827", "theme.borderColor": "#C3CCDD",
        "theme.sidebar.backgroundColor": "#EDF1F8", "theme.sidebar.secondaryBackgroundColor": "#FFFFFF",
        "theme.sidebar.textColor": "#111827",
    },
}

# Status / accent colours written inline in the HTML (app.py, review_panel.py, run_dashboard.py) are made for dark
# cards. In light mode each one is replaced by a darker shade of the same hue with at least 4.5:1 on white.
LIGHT_INK = {
    "#34D399": "#047857", "#FBBF24": "#B45309", "#F87171": "#B91C1C", "#F97316": "#C2410C", "#FB923C": "#C2410C",
    "#60A5FA": "#1D4ED8", "#4FACFE": "#0369A1", "#38BDF8": "#0369A1", "#00F2FE": "#0E7490", "#A78BFA": "#6D28D9",
    "#818CF8": "#4338CA", "#F472B6": "#BE185D", "#F59E0B": "#B45309", "#9CA3AF": "#4B5563", "#6B7280": "#4B5563",
    "#D1D5DB": "#2F3B4F", "#CBD5E1": "#2F3B4F", "#E5E7EB": "#111827",
}


def normalize(mode: str | None) -> str:
    return LIGHT if str(mode or "").lower() in {LIGHT, QUERY_LIGHT} else DARK


def css_variables(mode: str) -> str:
    """The :root block for app.py's style sheet; --cx is the readable text colour of the element's accent --c."""
    pal = PALETTES[normalize(mode)]
    lines = "".join(f"--{k}: {v}; " for k, v in pal.items())
    return (":root { " + lines + "} "
            "* { --cx: color-mix(in srgb, var(--c, #888888) var(--acc-k), var(--acc-base)); } "
            ".stApp::before, .stApp::after { opacity: calc(.6 * var(--deco)) !important; }")


def _rgb(hex_color: str) -> str:
    h = hex_color.lstrip("#")
    return "rgb({}, {}, {})".format(*(int(h[i:i + 2], 16) for i in (0, 2, 4)))


def light_overrides() -> str:
    """
    Light mode only: inline status colours, white-on-dark table lines and the code view. Streamlit renders the
    markdown HTML through React, which rewrites style="color:#34D399" as "color: rgb(52, 211, 153);", so both
    spellings are matched (the colour has to start the style or follow a ';', so background-color is not hit).
    """
    rules = []
    for dark, light in LIGHT_INK.items():
        spellings = (f"color:{dark}", f"color:{dark.lower()}", f"color: {dark}", f"color: {_rgb(dark)}")
        selectors = []
        for spelled in spellings:
            selectors += [f'[style^="{spelled}"]', f'[style*=";{spelled}"]', f'[style*="; {spelled}"]']
        rules.append(", ".join(selectors) + f" {{ color: {light} !important; }}")
    rules.append('[style*="rgba(255,255,255"], [style*="rgba(255, 255, 255"] { border-color: var(--border) !important; }')
    rules.append('[style*="background:rgba(255,255,255,.04)"], [style*="background: rgba(255, 255, 255, 0.04)"]'
                 ' { background: var(--card-2) !important; }')
    return "\n".join(rules)


def ink(color: str, mode: str) -> str:
    """Text colour for an accent drawn inside the network SVG (an iframe the page CSS does not reach)."""
    if normalize(mode) != LIGHT:
        return color
    known = LIGHT_INK.get(str(color).upper())
    if known:
        return known
    match = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(color or ""))
    if not match:
        return color
    r, g, b = (int(match.group(1)[i:i + 2], 16) for i in (0, 2, 4))
    return "#{:02X}{:02X}{:02X}".format(*(round(c * 0.58) for c in (r, g, b)))


def apply_streamlit_theme(mode: str) -> bool:
    """Set Streamlit's theme options for mode. True if something changed (the caller reruns once to send it)."""
    from streamlit import config

    changed = False
    for key, value in STREAMLIT_OPTIONS[normalize(mode)].items():
        try:
            if config.get_option(key) != value:
                config.set_option(key, value, where_defined="master_agent_projesi/theme.py")
                changed = True
        except Exception:  # an option this Streamlit version does not know: the CSS still applies
            continue
    return changed
