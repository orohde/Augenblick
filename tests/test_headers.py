"""Every answer carries the headers that keep the browser from guessing, framing and telling."""


def test_security_headers_on_every_answer(anonymous):
    for path in ("/", "/api/version", "/api/photos"):
        res = anonymous.get(path)
        assert res.headers["x-content-type-options"] == "nosniff", path
        assert res.headers["x-frame-options"] == "SAMEORIGIN", path
        assert res.headers["referrer-policy"] == "same-origin", path
        assert "frame-ancestors 'self'" in res.headers["content-security-policy"], path


def test_maps_only_through_the_shared_file():
    """fundament/maps.js names the address of the app to OpenStreetMap and follows the switch in the settings."""
    from pathlib import Path

    import augenblick
    static = Path(augenblick.__file__).parent / "static"
    scripts = "".join(p.read_text(encoding="utf-8") for p in static.glob("*.js"))
    assert "L.tileLayer(" not in scripts and "OsmMap.tiles(" in scripts and "'no-referrer'" not in scripts
    assert "fundament/maps.js" in (static / "index.html").read_text(encoding="utf-8")
