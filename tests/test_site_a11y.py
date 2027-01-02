"""WCAG 2.2 AA, dependency, and accessible-markup checks for the docs site."""

from __future__ import annotations

import json
import pathlib
import re
import unittest
from html.parser import HTMLParser

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SITE_DIR = REPO_ROOT / "site"
DIST_DIR = SITE_DIR / "dist"


def _relative_luminance(hex_color: str) -> float:
    value = hex_color.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6:
        raise ValueError(f"Expected 6-digit hex color, got {hex_color!r}")
    channels = [int(value[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        for c in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast_ratio(fg: str, bg: str) -> float:
    l1 = _relative_luminance(fg)
    l2 = _relative_luminance(bg)
    lighter, darker = (l1, l2) if l1 >= l2 else (l2, l1)
    return (lighter + 0.05) / (darker + 0.05)


def _extract_vars(block: str) -> dict[str, str]:
    return {
        name: val.strip()
        for name, val in re.findall(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", block)
    }


def _extract_rule_block(css: str, selector_substring: str) -> str:
    idx = css.find(selector_substring)
    if idx == -1:
        raise AssertionError(f"Selector containing {selector_substring!r} not found")
    start = css.find("{", idx)
    if start == -1:
        raise AssertionError(f"Opening brace not found for {selector_substring!r}")
    depth = 0
    for pos in range(start, len(css)):
        if css[pos] == "{":
            depth += 1
        elif css[pos] == "}":
            depth -= 1
            if depth == 0:
                return css[start + 1 : pos]
    raise AssertionError(f"Closing brace not found for {selector_substring!r}")


class _SiteHtmlInspector(HTMLParser):
    """Lightweight HTML structure collector for built Astro/Starlight pages."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, dict[str, str]]] = []
        self.tables: list[tuple[bool, dict[str, str] | None]] = []
        self.pres: list[dict[str, str]] = []
        self.figures: list[dict[str, str]] = []
        self.diagram_scrolls: list[dict[str, str]] = []
        self.header_imgs: list[dict[str, str]] = []
        self.search_btn_kbds: list[dict[str, str]] = []
        self.figcaptions: int = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v if v is not None else "") for k, v in attrs}
        if tag == "table":
            wrapper = next(
                (
                    a
                    for t, a in reversed(self.stack)
                    if t == "div" and "sl-table-scroll" in a.get("class", "").split()
                ),
                None,
            )
            self.tables.append((wrapper is not None, wrapper))
        elif tag == "div" and "pipeline-diagram-scroll" in attr_map.get("class", "").split():
            self.diagram_scrolls.append(attr_map)
        elif tag == "pre":
            self.pres.append(attr_map)
        elif tag == "figure":
            self.figures.append(attr_map)
        elif tag == "figcaption":
            self.figcaptions += 1
        elif tag == "img":
            if any(t == "header" for t, _ in self.stack):
                self.header_imgs.append(attr_map)
        elif (
            tag == "kbd"
            and self.stack
            and self.stack[-1][0] == "button"
            and "data-open-modal" in self.stack[-1][1]
        ):
            # Only check the outer <kbd> directly inside button[data-open-modal].
            self.search_btn_kbds.append(attr_map)
        self.stack.append((tag, attr_map))

    def handle_endtag(self, tag: str) -> None:
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx][0] == tag:
                del self.stack[idx:]
                break


class TestSiteDependenciesAndSource(unittest.TestCase):
    def test_package_json_versions_and_overrides(self) -> None:
        pkg = json.loads((SITE_DIR / "package.json").read_text(encoding="utf-8"))
        deps = pkg.get("dependencies", {})
        self.assertEqual(deps.get("@mcptoolshop/site-theme"), "^2.4.1")
        overrides = pkg.get("overrides", {})
        self.assertEqual(overrides.get("postcss-selector-parser"), "^7.2.1")
        self.assertEqual(overrides.get("css-what"), "^8.1.0")
        self.assertEqual(overrides.get("domutils"), "^4.1.2")

    def test_global_css_edge_contrast_and_wcag_rules(self) -> None:
        css = (SITE_DIR / "src/styles/global.css").read_text(encoding="utf-8")
        theme_vars = _extract_vars(_extract_rule_block(css, "@theme"))
        for token in ("--color-edge", "--color-edge-interactive"):
            self.assertIn(token, theme_vars)
            color = theme_vars[token]
            self.assertGreaterEqual(
                _contrast_ratio(color, "#09090b"), 3.0, f"{token} on dark surface"
            )
            self.assertGreaterEqual(
                _contrast_ratio(color, "#18181b"), 3.0, f"{token} on dark raised"
            )
            self.assertGreaterEqual(
                _contrast_ratio(color, "#ffffff"), 3.0, f"{token} on light surface"
            )
            self.assertGreaterEqual(
                _contrast_ratio(color, "#f4f4f5"), 3.0, f"{token} on light raised"
            )

        self.assertIn("overflow-x: clip", css)
        self.assertIn("min-width: 0", css)
        self.assertIn("overflow-wrap: anywhere", css)
        self.assertIn("flex-wrap: wrap", css)
        components_block = _extract_rule_block(css, "@layer components")
        self.assertIn("min-height: 24px", components_block)
        self.assertIn("min-width: 24px", components_block)
        self.assertIn("[data-site-theme-copy]", components_block)
        self.assertIn(":focus-visible", components_block)

    def test_starlight_custom_css_scoped_themes_and_contrast(self) -> None:
        css = (SITE_DIR / "src/styles/starlight-custom.css").read_text(encoding="utf-8")
        # Ensure no bare :root rule leaks dark tokens into light mode.
        self.assertIsNone(
            re.search(r"(^|[}\s]):root\s*[{,]", css),
            "Found bare :root selector in starlight-custom.css",
        )
        dark_vars = _extract_vars(_extract_rule_block(css, ":root:not([data-theme='light'])"))
        light_vars = _extract_vars(_extract_rule_block(css, ":root[data-theme='light']"))

        for bg in ("#09090b", "#0c0c0f", "#18181b"):
            for token in (
                "--sl-color-white",
                "--sl-color-gray-1",
                "--sl-color-gray-2",
                "--sl-color-gray-3",
                "--sl-color-text",
                "--sl-color-text-accent",
                "--sl-color-accent",
                "--sl-color-accent-high",
            ):
                ratio = _contrast_ratio(dark_vars[token], bg)
                self.assertGreaterEqual(ratio, 4.5, f"DARK {token}={dark_vars[token]} on {bg}: {ratio:.2f}")
            for token in ("--sl-color-hairline", "--sl-color-hairline-light", "--sl-color-hairline-shade"):
                ratio = _contrast_ratio(dark_vars[token], bg)
                self.assertGreaterEqual(ratio, 3.0, f"DARK {token}={dark_vars[token]} on {bg}: {ratio:.2f}")

        # Dark active sidebar links and focused skip links pair --sl-color-text-invert
        # on --sl-color-text-accent and --sl-color-bg-accent.
        self.assertGreaterEqual(
            _contrast_ratio(dark_vars["--sl-color-text-invert"], dark_vars["--sl-color-text-accent"]),
            4.5,
        )
        self.assertGreaterEqual(
            _contrast_ratio(dark_vars["--sl-color-text-invert"], dark_vars["--sl-color-bg-accent"]),
            4.5,
        )
        # Search input placeholder (--sl-color-gray-3 on --sl-color-black) >= 4.5:1.
        self.assertGreaterEqual(
            _contrast_ratio(dark_vars["--sl-color-gray-3"], dark_vars["--sl-color-black"]),
            4.5,
        )

        for bg in ("#ffffff", "#f4f4f5"):
            for token in (
                "--sl-color-white",
                "--sl-color-gray-1",
                "--sl-color-gray-2",
                "--sl-color-gray-3",
                "--sl-color-gray-4",
                "--sl-color-text",
                "--sl-color-text-accent",
                "--sl-color-accent",
                "--sl-color-accent-high",
            ):
                ratio = _contrast_ratio(light_vars[token], bg)
                self.assertGreaterEqual(ratio, 4.5, f"LIGHT {token}={light_vars[token]} on {bg}: {ratio:.2f}")
            for token in ("--sl-color-hairline", "--sl-color-hairline-light", "--sl-color-hairline-shade"):
                ratio = _contrast_ratio(light_vars[token], bg)
                self.assertGreaterEqual(ratio, 3.0, f"LIGHT {token}={light_vars[token]} on {bg}: {ratio:.2f}")

        self.assertGreaterEqual(
            _contrast_ratio(light_vars["--sl-color-text-invert"], light_vars["--sl-color-text-accent"]),
            4.5,
        )
        self.assertGreaterEqual(
            _contrast_ratio(light_vars["--sl-color-text-invert"], light_vars["--sl-color-bg-accent"]),
            4.5,
        )
        self.assertGreaterEqual(
            _contrast_ratio(light_vars["--sl-color-gray-3"], light_vars["--sl-color-black"]),
            4.5,
        )
        # Table scroll wrapper, diagram scroll wrapper, and search border/placeholder rules.
        table_rule = _extract_rule_block(css, ".sl-table-scroll table")
        self.assertIn("display: table;", table_rule)
        diagram_scroll_rule = _extract_rule_block(css, ".pipeline-diagram-scroll {")
        self.assertIn("overflow-x: auto;", diagram_scroll_rule)
        self.assertIn(".pipeline-diagram-scroll:focus-visible", css)
        placeholder_rule = _extract_rule_block(
            css, "#starlight__search .pagefind-ui__search-input::placeholder"
        )
        self.assertIn("opacity: 1;", placeholder_rule)
        self.assertIn("color: var(--sl-color-gray-3);", placeholder_rule)
        # Light accent-low highlight surface stays readable.
        self.assertGreaterEqual(
            _contrast_ratio(light_vars["--sl-color-accent"], light_vars["--sl-color-accent-low"]),
            4.5,
        )
        self.assertGreaterEqual(
            _contrast_ratio(light_vars["--sl-color-accent-high"], light_vars["--sl-color-accent-low"]),
            4.5,
        )

    def test_components_config_and_diagram_source(self) -> None:
        astro_cfg = (SITE_DIR / "astro.config.mjs").read_text(encoding="utf-8")
        self.assertIn("Search: './src/components/Search.astro'", astro_cfg)
        self.assertIn("MarkdownContent: './src/components/MarkdownContent.astro'", astro_cfg)
        self.assertIn("focusableCodeBlocksPlugin", astro_cfg)
        # If logo is configured, alt must be empty when visible title renders.
        logo_match = re.search(r"\blogo\s*:\s*\{[^}]*\}", astro_cfg)
        if logo_match:
            self.assertIn("alt: ''", logo_match.group(0))

        search = (SITE_DIR / "src/components/Search.astro").read_text(encoding="utf-8")
        self.assertIn("import { Icon } from '@astrojs/starlight/components';", search)
        self.assertIn('aria-hidden="true"', search)
        self.assertIn("border: 1px solid var(--sl-color-hairline);", search)
        self.assertIn(".pagefind-ui__search-input::placeholder", search)
        self.assertIn("opacity: 1;", search)
        self.assertIn("MutationObserver", search)
        self.assertIn("disconnectedCallback", search)
        self.assertIn(".pagefind-ui__message", search)
        self.assertIn("'role', 'status'", search)
        self.assertIn("'aria-live', 'polite'", search)
        self.assertIn("'aria-atomic', 'true'", search)

        md_content = (SITE_DIR / "src/components/MarkdownContent.astro").read_text(encoding="utf-8")
        self.assertIn("sl-table-scroll", md_content)
        self.assertIn('tabindex="0"', md_content)
        self.assertIn('role="region"', md_content)

        index_astro = (SITE_DIR / "src/pages/index.astro").read_text(encoding="utf-8")
        self.assertIn("ResizeObserver", index_astro)
        self.assertIn("data-a11y-scroll", index_astro)

        handbook_md = (SITE_DIR / "src/content/docs/handbook/index.md").read_text(encoding="utf-8")
        self.assertIn('class="pipeline-diagram-scroll"', handbook_md)
        self.assertIn('tabindex="0"', handbook_md)
        self.assertIn('role="region"', handbook_md)
        self.assertIn("aria-label=", handbook_md)
        self.assertIn('<pre aria-hidden="true">', handbook_md)
        self.assertIn("<figcaption>", handbook_md)


@unittest.skipUnless(DIST_DIR.is_dir(), "site/dist not built")
class TestSiteBuiltHtml(unittest.TestCase):
    def test_handbook_index_pipeline_diagram_accessible(self) -> None:
        html = (DIST_DIR / "handbook/index.html").read_text(encoding="utf-8")
        inspector = _SiteHtmlInspector()
        inspector.feed(html)
        diagram_figs = [
            f
            for f in inspector.figures
            if "pipeline-diagram" in f.get("class", "").split()
        ]
        self.assertEqual(len(diagram_figs), 1)
        self.assertEqual(len(inspector.diagram_scrolls), 1)
        scroll = inspector.diagram_scrolls[0]
        self.assertEqual(scroll.get("tabindex"), "0")
        self.assertEqual(scroll.get("role"), "region")
        self.assertGreater(len(scroll.get("aria-label", "").strip()), 20)
        self.assertGreaterEqual(inspector.figcaptions, 1)
        hidden_pres = [p for p in inspector.pres if p.get("aria-hidden") == "true"]
        self.assertEqual(len(hidden_pres), 1)

    def test_built_assets_preserve_contrast_scroll_and_live_region(self) -> None:
        css_assets = list((DIST_DIR / "_astro").glob("*.css"))
        combined_css = "\n".join(p.read_text(encoding="utf-8") for p in css_assets)
        self.assertRegex(combined_css, r"--sl-color-text-invert\s*:\s*#09090b")
        self.assertRegex(
            combined_css, r"\.sl-table-scroll\s+table\s*\{[^}]*display\s*:\s*table"
        )
        self.assertRegex(
            combined_css, r"\.pipeline-diagram-scroll\s*\{[^}]*overflow-x\s*:\s*auto"
        )
        self.assertRegex(
            combined_css,
            r"\.pagefind-ui__search-input::placeholder\s*\{[^}]*opacity\s*:\s*1",
        )

        js_assets = list((DIST_DIR / "_astro").glob("*.js"))
        handbook_html = (DIST_DIR / "handbook/index.html").read_text(encoding="utf-8")
        combined_js = handbook_html + "\n" + "\n".join(
            p.read_text(encoding="utf-8") for p in js_assets
        )
        self.assertIn("MutationObserver", combined_js)
        self.assertIn("disconnectedCallback", combined_js)
        self.assertIn("pagefind-ui__message", combined_js)
        self.assertIn("aria-live", combined_js)
        self.assertIn("aria-atomic", combined_js)

    def test_all_handbook_pages_tables_code_search_and_logo(self) -> None:
        handbook_pages = sorted((DIST_DIR / "handbook").rglob("index.html"))
        self.assertGreaterEqual(len(handbook_pages), 7)

        for page in handbook_pages:
            inspector = _SiteHtmlInspector()
            inspector.feed(page.read_text(encoding="utf-8"))

            # Every table must be wrapped in .sl-table-scroll with unique region label.
            table_labels: list[str] = []
            for is_wrapped, wrapper in inspector.tables:
                self.assertTrue(is_wrapped, f"Unwrapped <table> on {page}")
                assert wrapper is not None
                self.assertEqual(wrapper.get("tabindex"), "0", f"Missing tabindex on {page}")
                self.assertEqual(wrapper.get("role"), "region", f"Missing role on {page}")
                label = wrapper.get("aria-label", "").strip()
                self.assertTrue(label, f"Empty table aria-label on {page}")
                table_labels.append(label)
            self.assertEqual(
                len(table_labels),
                len(set(table_labels)),
                f"Duplicate table aria-labels on {page}: {table_labels}",
            )

            # Every non-hidden <pre> must be keyboard-focusable with unique aria-label.
            pre_labels: list[str] = []
            for pre in inspector.pres:
                if pre.get("aria-hidden") == "true":
                    continue
                self.assertEqual(pre.get("tabindex"), "0", f"Missing pre tabindex on {page}")
                self.assertEqual(pre.get("role"), "region", f"Missing pre role on {page}")
                label = pre.get("aria-label", "").strip()
                self.assertTrue(label, f"Empty pre aria-label on {page}")
                pre_labels.append(label)
            self.assertEqual(
                len(pre_labels),
                len(set(pre_labels)),
                f"Duplicate pre aria-labels on {page}: {pre_labels}",
            )

            # Search button decorative <kbd> shortcut must be aria-hidden.
            self.assertTrue(inspector.search_btn_kbds, f"Missing search <kbd> on {page}")
            for kbd in inspector.search_btn_kbds:
                self.assertEqual(kbd.get("aria-hidden"), "true", f"Visible shortcut kbd on {page}")

            # No header logo <img> duplicates visible title text.
            for img in inspector.header_imgs:
                self.assertEqual(img.get("alt"), "", f"Non-empty header logo alt on {page}: {img}")

    def test_landing_page_code_regions_and_resize_observer(self) -> None:
        html = (DIST_DIR / "index.html").read_text(encoding="utf-8")
        inspector = _SiteHtmlInspector()
        inspector.feed(html)
        self.assertGreaterEqual(len(inspector.pres), 4)
        labels = []
        for pre in inspector.pres:
            self.assertEqual(pre.get("tabindex"), "0")
            self.assertEqual(pre.get("role"), "region")
            label = pre.get("aria-label", "").strip()
            self.assertTrue(label)
            labels.append(label)
        self.assertEqual(len(labels), len(set(labels)))

        js_assets = list((DIST_DIR / "_astro").glob("*.js"))
        combined_scripts = html + "\n" + "\n".join(
            p.read_text(encoding="utf-8") for p in js_assets
        )
        self.assertIn("ResizeObserver", combined_scripts)
        self.assertIn("data-a11y-scroll", combined_scripts)


if __name__ == "__main__":
    unittest.main()
