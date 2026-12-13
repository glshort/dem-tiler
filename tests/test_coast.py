"""Easing a neighbour's coastline toward the mapped one (made-up coasts: mapped land in the west, neighbour in the east, sea in the north)."""
import numpy as np
import pytest
import shapely
from shapely.affinity import rotate, scale
from shapely.geometry import Point, Polygon, box

from tiler.core.coast import ease_coast

BORDER = box(-30_000, -20_000, 30_000, 20_000)
MAPPED = box(-30_000, -20_000, 0, 0)                 # its coast runs along y = 0 and the shared border along x = 0


def neighbour(y, west=0):
    return box(west, -20_000, 30_000, y)


def ease(land, near, ratio=10, max_m=1_000, border=BORDER):
    new, found = ease_coast(near.difference(land), land, border, ratio, max_m)
    assert new.is_valid and new.intersection(land).area < 1
    return new, found


def coast_y(g, x):
    return shapely.intersection(g, shapely.linestrings([[x, -5_000], [x, 5_000]])).bounds[3]


@pytest.mark.parametrize("turn", [0, 37, 200])
@pytest.mark.parametrize("flip", [1, -1])
@pytest.mark.parametrize("step, west, how", [(-100, 0, "add"), (-100, -300, "add"), (100, 0, "trim"), (100, -300, "trim"), (-600, -300, "add")])
def test_step_is_eased(step, west, how, flip, turn):
    """Neighbour too short or too long, with or without overlapping sources, in any direction: the coast starts at the mapped corner and
    is back on its own line after 10 x the step."""
    def there(g):
        return rotate(scale(g, flip, 1, origin=(0, 0)), turn, origin=(0, 0))

    def back(g):
        return scale(rotate(g, -turn, origin=(0, 0)), flip, 1, origin=(0, 0))
    land, near = there(MAPPED), there(neighbour(step, west))
    new, found = ease(land, near, border=there(BORDER))
    assert [r["how"] for r in found] == [how]
    assert found[0]["step_m"] == pytest.approx(abs(step), rel=0.1)
    new, n = back(new), 10 * abs(step)
    assert coast_y(new, 1) == pytest.approx(0, abs=0.07 * abs(step))
    assert coast_y(new, n / 2) == pytest.approx(step / 2, abs=0.07 * abs(step))
    assert coast_y(new, n * 1.1) == pytest.approx(step, abs=0.1)
    assert new.intersection(box(-30_000, 1, -1, 20_000)).area < 1                # nothing left in front of the mapped coast


def test_nothing_to_do():
    """Coasts that meet, a step too small to matter, the setting off, and a coast that meets the border at a slant."""
    for near in (neighbour(0), neighbour(-5)):
        new, found = ease(MAPPED, near)
        assert not found and new.equals(near)
    assert not ease(MAPPED, neighbour(-100), ratio=0)[1]
    slant = [(-30_000, 20_000), (30_000, -20_000)]
    land = Polygon([(-30_000, -20_000), (0, -20_000), (0, 0), slant[0]])
    near = Polygon([(0, -20_000), slant[1], (0, 0)])
    assert not ease(land, near)[1]


def test_big_step_is_only_reported():
    new, found = ease(MAPPED, neighbour(-1_500))
    assert [r["how"] for r in found] == ["skipped"] and "1000 m" in found[0]["why"]
    assert new.equals(neighbour(-1_500))


def test_fjord_on_the_border_stays():
    """The border runs into the head of a fjord: both banks belong to different countries and stay as they are."""
    for width in (150, 600, 3_000):
        wiggle = np.array([(150 * np.sin(y / 700), y) for y in range(-8_000, 1, 100)])
        fjord = Polygon(np.vstack([wiggle - [width / 2, 0], (wiggle + [width / 2, 0])[::-1]]))
        land, near = MAPPED.difference(fjord), neighbour(0).difference(fjord)
        new, found = ease(land, near)
        assert new.equals(near), (width, found)


def test_inlet_stays_open():
    """An inlet inside the eased stretch keeps its way to the sea, and a lagoon is not closed off."""
    inlet = box(300, -3_000, 340, 0)
    near = neighbour(-100).difference(inlet)
    new, found = ease(MAPPED, near)
    assert found[0]["how"] == "add"
    sea = [p for p in shapely.get_parts(BORDER.difference(shapely.union_all([MAPPED, new]))) if p.area > 1]
    assert len(sea) == 1 and sea[0].contains(Point(320, -2_000))


def test_natural_coast_keeps_its_shape():
    """A ragged coast is moved, not replaced by a straight line."""
    x = np.arange(0, 30_001, 50.0)
    y = -100 + 40 * np.sin(x / 90)
    near = Polygon([(0, -20_000), *zip(x, y), (30_000, -20_000)][::-1])
    new, found = ease(MAPPED, near)
    assert [r["how"] for r in found] == ["add"]
    assert new.contains(near.buffer(-0.1))
    at = [coast_y(new, v) for v in (150, 420)]                                    # a crest and the trough after it
    assert at[0] - at[1] > 40
