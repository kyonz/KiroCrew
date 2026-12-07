"""Pre-boot Branding: the served shell and manifest, patched while Branding is active."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.config.sections_white_label import WhiteLabelConfig
from kiro_crew.white_label import shell

_REPO = Path(__file__).resolve().parents[1]
_LOGO = "logo-0123456789ab.png"
_FAVICON = "favicon-ba9876543210.ico"


def _built_shell(base: str = "/") -> str:
    """The source shell with Vite's base placeholder filled in, as a build emits it."""
    source = (_REPO / "website" / "index.html").read_text(encoding="utf-8")
    return source.replace("%BASE_URL%", base)


def _manifest() -> str:
    return (_REPO / "website" / "public" / "manifest.json").read_text(encoding="utf-8")


def test_an_inactive_config_serves_the_shell_byte_for_byte() -> None:
    built = _built_shell()
    cfg = WhiteLabelConfig(lock_theme=True, hidden_surfaces=["memory"], short_name="X")
    assert shell.patch_index_html(built, cfg) is built
    assert shell.patch_manifest(_manifest(), cfg) == _manifest()


def test_the_product_name_sets_the_title_and_the_meta() -> None:
    out = shell.patch_index_html(_built_shell(), WhiteLabelConfig(product_name="Acme"))
    assert "<title>Acme</title>" in out
    assert "<title>Kiro Crew</title>" not in out
    assert out.count('<meta name="kirocrew-product-name" content="Acme" />') == 1
    assert out.index("kirocrew-product-name") < out.index("</head>")


def test_every_injected_value_is_html_escaped() -> None:
    name = '"><script>alert(1)</script>'
    out = shell.patch_index_html(_built_shell(), WhiteLabelConfig(product_name=name))
    assert "<script>alert(1)</script>" not in out
    assert "&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in out


def test_the_theme_colour_replaces_the_stock_meta() -> None:
    out = shell.patch_index_html(_built_shell(), WhiteLabelConfig(theme_color="#112233"))
    assert '<meta name="theme-color" content="#112233" />' in out
    assert 'content="#0d0f12"' not in out.split("<title>")[0]


def test_the_theme_colour_injects_the_brand_accent_meta_while_it_is_on() -> None:
    out = shell.patch_index_html(_built_shell(), WhiteLabelConfig(theme_color="#112233"))
    assert out.count('<meta name="kirocrew-brand-accent" content="#112233" />') == 1
    assert out.index("kirocrew-brand-accent") < out.index("</head>")
    off = WhiteLabelConfig(theme_color="#112233", brand_accent=False)
    assert "kirocrew-brand-accent" not in shell.patch_index_html(_built_shell(), off)
    unset = WhiteLabelConfig(product_name="Acme")
    assert "kirocrew-brand-accent" not in shell.patch_index_html(_built_shell(), unset)


def test_the_brand_accent_meta_is_html_escaped() -> None:
    # The validator never admits this, but the patch must not trust that.
    cfg = WhiteLabelConfig(theme_color='"><script>x</script>')
    out = shell.patch_index_html(_built_shell(), cfg)
    assert "<script>x</script>" not in out
    assert 'name="kirocrew-brand-accent" content="&quot;&gt;&lt;script&gt;' in out


def test_the_favicon_wins_over_the_logo_for_the_tab_icon() -> None:
    out = shell.patch_index_html(_built_shell(), WhiteLabelConfig(logo=_LOGO, favicon=_FAVICON))
    assert (
        '<link rel="icon" href="/api/white-label/assets/favicon?v=ba9876543210" '
        'type="image/x-icon" />'
    ) in out
    assert '<link rel="apple-touch-icon" href="/api/white-label/assets/logo?v=0123456789ab" />' in (
        out
    )


def test_the_logo_is_the_tab_icon_when_no_favicon_is_set() -> None:
    out = shell.patch_index_html(_built_shell(), WhiteLabelConfig(logo=_LOGO))
    assert 'href="/api/white-label/assets/logo?v=0123456789ab" type="image/png"' in out


def test_a_sub_path_build_keeps_its_base_on_the_icon() -> None:
    out = shell.patch_index_html(_built_shell("/crew/"), WhiteLabelConfig(favicon=_FAVICON))
    assert 'href="/crew/api/white-label/assets/favicon?v=ba9876543210"' in out


def test_a_shell_without_the_stock_tags_gets_them_inserted() -> None:
    bare = "<html><head></head><body></body></html>"
    out = shell.patch_index_html(
        bare, WhiteLabelConfig(product_name="Acme", theme_color="#112233", favicon=_FAVICON)
    )
    head = out.split("</head>")[0]
    assert "<title>Acme</title>" in head
    assert 'name="theme-color"' in head
    assert 'rel="icon"' in head


def test_the_manifest_is_renamed_recoloured_and_reiconed() -> None:
    cfg = WhiteLabelConfig(product_name="Acme Agent", theme_color="#112233", logo=_LOGO)
    doc = json.loads(shell.patch_manifest(_manifest(), cfg))
    assert doc["name"] == "Acme Agent"
    assert doc["short_name"] == "Acme Agent"
    assert doc["theme_color"] == "#112233"
    assert doc["icons"] == [
        {
            "src": "api/white-label/assets/logo?v=0123456789ab",
            "sizes": "any",
            "type": "image/png",
            "purpose": "any",
        }
    ]
    assert "screenshots" not in doc
    assert "Kiro Crew" not in json.dumps(doc)
    assert doc["share_target"] == json.loads(_manifest())["share_target"]


def test_the_manifest_short_name_prefers_its_own_field() -> None:
    cfg = WhiteLabelConfig(product_name="Acme Agent Platform", short_name="Acme")
    doc = json.loads(shell.patch_manifest(_manifest(), cfg))
    assert doc["short_name"] == "Acme"
    assert doc["icons"] == json.loads(_manifest())["icons"]
    assert all("Acme Agent Platform" in shot["label"] for shot in doc["screenshots"])


def test_an_unparseable_manifest_is_served_unchanged() -> None:
    assert shell.patch_manifest("{not json", WhiteLabelConfig(product_name="A")) == "{not json"


def test_the_runtime_patch_follows_the_config_in_force(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.white_label as white_label

    current = {"cfg": WhiteLabelConfig()}
    monkeypatch.setattr(white_label, "current_config", lambda: current["cfg"])
    built = _built_shell()

    assert shell.branded_index_html(built) is built
    current["cfg"] = WhiteLabelConfig(product_name="Acme")
    first = shell.branded_index_html(built)
    assert "<title>Acme</title>" in first
    assert shell.branded_index_html(built) is first
    current["cfg"] = WhiteLabelConfig(product_name="Other")
    assert "<title>Other</title>" in shell.branded_index_html(built)


def test_an_unreadable_config_serves_the_stock_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.white_label as white_label

    def _boom() -> WhiteLabelConfig:
        raise OSError("unreadable")

    monkeypatch.setattr(white_label, "current_config", _boom)
    built = _built_shell()
    assert shell.branded_index_html(built) is built
