"""The New project dialog's tree of the world: places, recipes, greyed-out places, search, one recipe at a time."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from tiler.ui import regions
from tiler.ui.new_project import CODE, NewProjectDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def walk(nodes, path=()):
    for n in nodes:
        yield path + (n["n"],), n
        yield from walk(n.get("k", []), path + (n["n"],))


def test_world_list():
    places = {n["c"]: path for path, n in walk(regions.world()) if "c" in n}
    assert len(places) > 5000 and len([c for c in places if "-" not in c]) == 249                  # every ISO 3166-1 country, and its parts
    assert places["US-IA"] == ("North America", "Northern America", "United States", "Iowa")
    assert places["NO-21"][:3] == ("Europe", "Northern Europe", "Norway") and places["GL"][-1] == "Greenland"
    assert places["FR-75C"][:4] == ("Europe", "Western Europe", "France", "Île-de-France")           # nested by ISO's parent codes
    for recipe in regions.recipes():                                                                # every code a recipe has is in the tree
        assert recipe.codes <= places.keys(), recipe.name
    assert regions.recipe_of("US-DC").name == regions.US_STATES and regions.recipe_of("US-PR") is None and regions.recipe_of("FR") is None


def item(dialog, code):
    return next(i for i in dialog._items() if i.data(0, CODE) == code)


def test_tree(app, tmp_path):
    d = NewProjectDialog(tmp_path)
    assert len(d._pickable) == 51 + 2
    france, usa = item(d, "FR"), item(d, "US")
    assert not france.flags() & Qt.ItemFlag.ItemIsUserCheckable and "No recipe" in france.toolTip(0)
    assert not usa.flags() & Qt.ItemFlag.ItemIsUserCheckable and "some of its parts" in usa.toolTip(0)
    assert france.foreground(0).color() != usa.foreground(0).color()                                 # grey, and not grey
    assert usa.parent().isExpanded() and not usa.isExpanded()                                       # open down to the countries with recipes

    d.search.setText("us-ia")                                                                       # by code: whole, or after the dash
    assert not item(d, "US-IA").isHidden() and usa.isExpanded() and item(d, "US-OH").isHidden()
    d.search.setText("ia")
    assert not item(d, "US-IA").isHidden() and not item(d, "US-GA").isHidden()                       # IA as a code, Georgia by name
    d.search.setText("")
    assert not item(d, "US-OH").isHidden() and not usa.isExpanded()

    d.pick("US-IA", "US-MO")
    assert d.codes == ["US-IA", "US-MO"] and d.region == regions.US_STATES and d.states == ["IA", "MO"]
    item(d, "NO-21").setCheckState(0, Qt.CheckState.Checked)                                        # another recipe: the states are unticked
    assert d.codes == ["NO-21"] and d.region == "Svalbard" and d.states == [] and d.ok.isEnabled()
    item(d, "GL").setCheckState(0, Qt.CheckState.Checked)                                           # one at a time for a recipe of one place
    assert d.codes == ["GL"] and d.name.text() == "Greenland"
    d.only.setChecked(True)
    assert france.isHidden() and not usa.isHidden() and not item(d, "NO").isHidden() and item(d, "NO-03").isHidden()
    d.kind.setCurrentIndex(0)
    assert d.codes == [] and d.region is None and d.places_part.isHidden()
