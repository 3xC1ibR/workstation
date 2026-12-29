from xml.etree import ElementTree

from directory_server import attach_manifest
from directory_store import APPLICATION_ICONS, DirectoryStore


def test_bundled_icons_work_without_an_upstream(tmp_path):
    store = DirectoryStore(tmp_path)
    assert {"kitchen-music", "tailnet:reader", "mandarin-acquisition"} <= APPLICATION_ICONS.keys()
    for identifier, artwork in APPLICATION_ICONS.items():
        item = {"id": identifier}
        store._attach_icon(item, None)
        assert "?v=" in item["icon_url"]
        assert ":" not in item["icon_url"]
        assert store.icon_bytes(identifier) == (artwork, "image/svg+xml")
        assert ElementTree.fromstring(artwork).get("viewBox") == "0 0 100 100"


def test_existing_manifest_and_unrelated_sites_are_preserved():
    page = b'<head><link rel="manifest" href="./custom.webmanifest"></head>'
    assert attach_manifest(page, "proxy", "sample") == page
    output = attach_manifest(page, "proxy", "kitchen-music")
    assert b"/api/icons/kitchen-music" in output
    assert output.count(b'rel="manifest"') == 1


def test_every_bundled_icon_has_a_home_screen_raster():
    from directory_store import APPLICATION_ICON_RASTERS

    assert APPLICATION_ICON_RASTERS.keys() == APPLICATION_ICONS.keys()
    for raster in APPLICATION_ICON_RASTERS.values():
        assert raster[:8] == b"\x89PNG\r\n\x1a\n"
        assert raster[16:24] == (180).to_bytes(4, "big") * 2


def test_home_screen_icon_is_declared_once():
    page = b"<html><head><title>Kitchen</title></head><body></body></html>"
    output = attach_manifest(page, "proxy", "kitchen-music")
    assert b'rel="apple-touch-icon" sizes="180x180" href="/api/icons/kitchen-music?format=png"' in output
    declared = b'<head><link rel="apple-touch-icon" href="touch.png"></head>'
    assert attach_manifest(declared, "proxy", "kitchen-music").count(b"apple-touch-icon") == 1
    assert b"apple-touch-icon" not in attach_manifest(page, "proxy", "sample")
