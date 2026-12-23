"""Light and dark mode for the whole dashboard: Streamlit's own theme switch + the custom pieces following it."""
import re
import tomllib
from pathlib import Path

import pytest

from stlc.ui import theme as T

ROOT = Path(__file__).parents[1]
VAR = re.compile(r"--stlc-[a-z0-9-]+(?=:)")


def test_both_themes_are_configured_and_the_switch_is_shown():
    cfg = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text())
    light, dark = cfg["theme"]["light"], cfg["theme"]["dark"]
    for key in ("primaryColor", "backgroundColor", "secondaryBackgroundColor", "textColor"):
        assert key in light and key in dark
    assert "base" not in cfg["theme"]                         # a fixed base would pin one theme
    assert cfg["client"]["toolbarMode"] in ("viewer", "auto", "developer")    # "minimal" hides the System / Light / Dark switch


def test_every_custom_colour_has_a_dark_value():
    assert set(VAR.findall(T.LIGHT_VARS)) == set(VAR.findall(T.DARK_VARS))
    rules = T.CSS.split("}\n.block-container", 1)[1]          # everything after the variable blocks
    fixed = [c for c in re.findall(r"#[0-9A-Fa-f]{3,8}\b", rules)]
    assert sorted(fixed) == ["#4F46E5", "#7C3AED", "#fff"]   # only the logo (gradient + its letters) keeps fixed colours


def test_report_preview_stays_a_white_page_in_dark_mode():
    tpl = (ROOT / "src" / "stlc" / "services" / "reporting" / "closure_report.html.j2").read_text()
    assert "html{background:#fff" in tpl.replace(" ", "")


def _chromium_ok() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _chromium_ok(), reason="Playwright Chromium is not installed (playwright install chromium)")
def test_custom_pieces_follow_the_theme_streamlit_paints():
    """The watcher reads the app background, so a switch from the menu re-colours cards, pills and the stepper at once."""
    from playwright.sync_api import sync_playwright
    script = T.THEME_WATCH.replace("<script>", "").replace("</script>", "")
    html = (T.CSS + '<div data-testid="stApp" style="background:#F8FAFC"><div class="stlc-card">x</div>'
            '<span class="stlc-pill ok">ok</span></div>')
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(color_scheme="light")
        page.set_content(html)
        page.add_script_tag(content=script)
        card = "() => [document.documentElement.dataset.stlcTheme, getComputedStyle(document.querySelector('.stlc-card')).backgroundColor," \
               " getComputedStyle(document.querySelector('.stlc-pill')).color]"
        assert page.evaluate(card) == ["light", "rgb(255, 255, 255)", "rgb(5, 150, 105)"]
        page.evaluate("document.querySelector('[data-testid=stApp]').style.background = '#0B1120'")     # user picks Dark
        page.wait_for_function("document.documentElement.dataset.stlcTheme === 'dark'", timeout=3000)
        assert page.evaluate(card) == ["dark", "rgb(21, 29, 49)", "rgb(52, 211, 153)"]
        page.evaluate("document.querySelector('[data-testid=stApp]').style.background = '#F8FAFC'")
        page.wait_for_function("document.documentElement.dataset.stlcTheme === 'light'", timeout=3000)
        # before the watcher has run, a dark computer already gets dark cards (no white flash)
        dark = b.new_page(color_scheme="dark")
        dark.set_content(T.CSS + '<div class="stlc-card">x</div>')
        assert dark.evaluate("getComputedStyle(document.querySelector('.stlc-card')).backgroundColor") == "rgb(21, 29, 49)"
        b.close()
