"""An earlier poop gone while she was at the tray (ADR-0035): the pixel measure."""

import io
from pathlib import Path

from PIL import Image

from ellie.watch import poop_eaten, poop_gone

FIXTURES = Path(__file__).parent.parent / "fixtures"
EATEN = FIXTURES / "coprophagy_20261201"
POOP = FIXTURES / "poop_0613"


def read(folder: Path, *names: str) -> list[bytes]:
    return [(folder / n).read_bytes() for n in names]


def test_the_poop_eaten_on_2026_12_01_is_seen_gone():
    """01:47 poop on the pad; she came back at 05:02 and ate it, crumbs were left."""
    shares = poop_gone(*read(EATEN, "poop_before.jpg", "poop_after.jpg", "before.jpg", "after.jpg"))
    assert shares is not None and shares[0] >= 0.9 and shares[1] < 0.1
    assert poop_eaten(shares)


def test_the_same_poop_still_there_is_not_eaten():
    before, after = read(POOP, "before.jpg", "after.jpg")
    shares = poop_gone(before, after, after, after)
    assert shares == (1.0, 1.0) and not poop_eaten(shares)


def test_a_poop_already_gone_before_the_visit_is_not_hers():
    """Somebody cleaned it before she came: it is not in BEFORE either."""
    before, after = read(POOP, "before.jpg", "after.jpg")
    assert not poop_eaten(poop_gone(before, after, before, before))


def test_frames_of_another_size_are_not_compared():
    """A Frigate fallback frame (detect stream) has another size: no answer."""
    poop_before, poop_after, before, after = read(
        EATEN, "poop_before.jpg", "poop_after.jpg", "before.jpg", "after.jpg"
    )
    small = io.BytesIO()
    Image.open(io.BytesIO(after)).resize((640, 360)).save(small, "JPEG")
    assert poop_gone(poop_before, poop_after, before, small.getvalue()) is None


def test_nothing_to_follow_without_a_poop():
    before, _ = read(POOP, "before.jpg", "after.jpg")
    assert poop_gone(before, before, before, before) is None
    assert not poop_eaten(None)
