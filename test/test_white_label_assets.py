"""The Branding asset store: magic-byte sniffing, the size cap, SVG refusal and storage."""

from __future__ import annotations

import hashlib

import pytest

from kiro_crew.white_label import assets

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 32
ICO = b"\x00\x00\x01\x00\x01\x00" + b"\x00" * 32


@pytest.mark.parametrize(
    ("data", "fmt"), [(PNG, "png"), (JPEG, "jpeg"), (WEBP, "webp"), (ICO, "ico")]
)
def test_each_accepted_format_is_sniffed_from_its_bytes(data: bytes, fmt: str) -> None:
    assert assets.sniff_format(data) == fmt
    assert assets.check_upload(data) == fmt


@pytest.mark.parametrize(
    "data",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        b'  <?xml version="1.0"?><svg/>',
        b"<!-- c --><svg></svg>",
    ],
)
def test_svg_is_refused_with_its_own_code(data: bytes) -> None:
    with pytest.raises(assets.AssetRefused) as info:
        assets.check_upload(data)
    assert info.value.code == "asset_svg_refused"


def test_an_html_document_named_like_an_image_is_refused() -> None:
    with pytest.raises(assets.AssetRefused) as info:
        assets.check_upload(b"<html><script>alert(1)</script></html>")
    assert info.value.code == "asset_unsupported_type"


def test_an_ico_header_with_no_images_is_not_an_icon() -> None:
    assert assets.sniff_format(b"\x00\x00\x01\x00\x00\x00") is None


def test_the_size_cap_is_one_mebibyte() -> None:
    assert assets.MAX_ASSET_BYTES == 1024 * 1024
    assets.check_upload(PNG + b"\x00" * (assets.MAX_ASSET_BYTES - len(PNG)))
    with pytest.raises(assets.AssetRefused) as info:
        assets.check_upload(PNG + b"\x00" * (assets.MAX_ASSET_BYTES - len(PNG) + 1))
    assert info.value.code == "asset_too_large"


def test_an_empty_upload_is_refused() -> None:
    with pytest.raises(assets.AssetRefused) as info:
        assets.check_upload(b"")
    assert info.value.code == "asset_empty"


def test_a_stored_asset_is_content_addressed_under_the_data_home() -> None:
    stored = assets.write_asset("logo", PNG)
    digest = hashlib.sha256(PNG).hexdigest()[:12]
    assert stored.name == f"logo-{digest}.png"
    assert stored.version == digest
    assert stored.content_type == "image/png"
    assert stored.size == len(PNG)
    assert (assets.asset_dir() / stored.name).read_bytes() == PNG
    assert assets.read_asset("logo", stored.name) == (stored, PNG)
    assert assets.asset_size("logo", stored.name) == len(PNG)


def test_the_same_bytes_store_under_the_same_name() -> None:
    assert assets.write_asset("favicon", ICO).name == assets.write_asset("favicon", ICO).name


def test_an_unknown_kind_is_refused() -> None:
    with pytest.raises(assets.AssetRefused) as info:
        assets.write_asset("wordmark", PNG)
    assert info.value.code == "unknown_asset_kind"


def test_a_name_of_another_kind_or_shape_is_never_read() -> None:
    stored = assets.write_asset("logo", PNG)
    assert assets.read_asset("favicon", stored.name) is None
    assert assets.read_asset("logo", "../config.json") is None
    assert assets.read_asset("logo", "") is None
    assert assets.asset_size("favicon", stored.name) is None


def test_a_stored_file_whose_bytes_changed_type_is_not_served() -> None:
    stored = assets.write_asset("logo", PNG)
    (assets.asset_dir() / stored.name).write_bytes(b"<svg onload=alert(1)>")
    assert assets.read_asset("logo", stored.name) is None


def test_a_missing_file_reads_as_none() -> None:
    assert assets.read_asset("logo", "logo-0123456789ab.png") is None


def test_remove_other_assets_keeps_the_named_file_and_other_kinds() -> None:
    old = assets.write_asset("logo", PNG)
    new = assets.write_asset("logo", JPEG)
    fav = assets.write_asset("favicon", ICO)
    stray = assets.asset_dir() / "notes.txt"
    stray.write_text("kept", encoding="utf-8")

    assets.remove_other_assets("logo", keep=new.name)

    names = {p.name for p in assets.asset_dir().iterdir()}
    assert names == {new.name, fav.name, "notes.txt"}
    assert old.name not in names


def test_remove_other_assets_with_no_directory_is_a_no_op() -> None:
    assets.remove_other_assets("logo", keep="")
    assert not assets.asset_dir().exists()
