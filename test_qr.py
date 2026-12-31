"""Optional independent decoder checks. No QR libraries required by the app."""

import re

import pytest

import qr


@pytest.mark.parametrize(
    "target", ["http://127.0.0.1:8766/#lot/1", "https://gallery.example/#lot/4567", "x" * 78]
)
def test_scan(target):
    zxing = pytest.importorskip("zxingcpp")
    image = pytest.importorskip("PIL.Image")
    raster = image.new("L", (410, 410), 255)
    for x, y in re.findall(rb"M(\d+) (\d+)h", qr.svg(target)):
        a, b = int(x) * 10, int(y) * 10
        raster.paste(0, (a, b, a + 10, b + 10))
    result = zxing.read_barcode(raster)
    assert result and result.text == target


def test_long_url():
    with pytest.raises(ValueError):
        qr.svg("x" * 79)
