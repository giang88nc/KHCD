from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_dynamic_customer_popup_delegates_camera_to_same_origin():
    script = (ROOT / "khcd" / "static" / "customer-popup.js").read_text(encoding="utf-8")

    assert 'frame.allow = "camera \'self\'";' in script
    assert "frame.allow = 'camera self';" not in script


def test_customer_pages_bust_the_fixed_popup_script_cache():
    for name in ("pawn_form.html", "customers_kk.html"):
        template = (ROOT / "khcd" / "templates" / name).read_text(encoding="utf-8")
        assert "customer-popup.js') }}?v=" in template
        assert "20261007.customer-qr" in template


def test_customer_popup_has_phone_photo_and_qr_bridge():
    frame = (ROOT / "khcd" / "static" / "customer-popup-frame.js").read_text(encoding="utf-8")
    picker = (ROOT / "khcd" / "static" / "pawn-camera-picker.js").read_text(encoding="utf-8")
    assert "kh-qr-photo" in frame and "picker-qr" in frame
    assert "qr_text:true" not in frame  # Raw QR is requested only by the authenticated server bridge.
    assert "?qr=1" in picker
    template = (ROOT / "khcd" / "templates" / "customers_kk.html").read_text(encoding="utf-8")
    assert "pawn-camera-picker.js" in template and "id=\"pawn-camera-picker\"" in template
