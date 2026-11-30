"""Floor pee measure in shadow (ADR-0034): colour change on the strip around the tray."""

from ellie.watch import floor_wet
from helpers import make_jpeg

TILES = (190, 120, 80)  # orange floor
# strip below the tray is x 0.36-0.78, y 0.68-0.80 of the frame (320x180: x 115-250, y 122-144)
DRY = make_jpeg(TILES)
PUDDLE = make_jpeg(TILES, box=(150, 124, 200, 140, (215, 175, 70)))  # yellow, glossy, as bright
FAR_PATCH = make_jpeg(TILES, box=(20, 150, 90, 165, (215, 175, 70)))  # in the far floor only
GREY = make_jpeg((120, 120, 120))


def test_a_yellow_puddle_below_the_tray_changes_the_strip():
    wet = floor_wet(DRY, PUDDLE)
    assert wet is not None and wet > 0.1
    assert floor_wet(DRY, DRY) == 0.0


def test_a_light_change_or_infrared_gives_no_answer():
    lamp = make_jpeg((150, 95, 60))  # the whole floor darker: normalised away, nothing changed
    assert floor_wet(DRY, lamp) == 0.0
    assert floor_wet(DRY, FAR_PATCH) is None  # the far floor itself changed: not comparable
    assert floor_wet(GREY, GREY) is None  # infrared (no saturation)
    assert floor_wet(DRY, make_jpeg(TILES, size=(160, 90))) is None
    assert floor_wet(b"not a jpeg", DRY) is None
