from xml.etree import ElementTree

from directory_server import attach_manifest
from directory_store import APPLICATION_ICONS, DirectoryStore


def test_bundled_icons_work_without_an_upstream(tmp_path):
    store = DirectoryStore(tmp_path)
    assert {"kitchen-music", "tailnet:reader", "tailnet:mandarin"} <= APPLICATION_ICONS.keys()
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
