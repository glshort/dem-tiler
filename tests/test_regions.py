"""The New project dialog's tree of the world: places, recipes, greyed-out places, parts made when opened, search, one recipe at a time."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from tiler.ui import regions
from tiler.ui.new_project import SHOWN_AT_MOST, NewProjectDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def walk(node, path=()):
    yield path + (node["n"],), node
    for k in node.get("k", []):
        yield from walk(k, path + (node["n"],))


def test_world_list():
    places = {n["c"]: path for path, n in walk(regions.world()) if "c" in n}
    assert len(places) > 5000 and len([c for c in places if "-" not in c]) == 249                  # every ISO 3166-1 country, and its parts
    assert places["US-IA"] == ("World", "North America", "United States", "Iowa")
    assert places["NO-21"][:3] == ("World", "Europe", "Norway") and places["GL"][-1] == "Greenland"
    assert places["FR-75C"][:4] == ("World", "Europe", "France", "Île-de-France")                    # nested by ISO's parent codes
    for recipe in regions.recipes():                                                                # every code a recipe has is in the tree
        assert recipe.codes <= places.keys(), recipe.name
    assert regions.recipe_of("US-DC").name == regions.US_STATES and regions.recipe_of("US-PR") is None and regions.recipe_of("JP") is None
    world = regions.world()
    assert world["has"] and not next(n for n in world["k"] if n["n"] == "Africa")["has"]
    assert [n["c"] for n, _ in regions.find("ile-de")] == ["FR-IDF"]                                # accents left out
    iowa = next(n for path, n in walk(world) if path[-1:] == ("Iowa",) and n.get("c") == "US-IA")
    assert len(iowa["k"]) == 99 and {"c"} & iowa["k"][0].keys() == set() and iowa["k"][0]["t"] == "County / district"   # counties, no ISO code
    assert ("World", "North America", "United States", "Iowa", "Story") in {above_names + (n["n"],) for n, above in regions.find("story")
                                                                            for above_names in [tuple(a["n"] for a in above)]}
    found = [n["c"] for n, _ in regions.find("ia", only=True)]
    states = [c for c in found if c.startswith("US-")]
    assert states[:2] == ["US-CA", "US-DC"] and "US-IA" in found and "US-OH" not in found                # tree order; IA as a code
    assert "HR" in found and "IN" not in found                                                      # Croatia: Countries; India: no recipe


def test_tree(app, tmp_path):
    d = NewProjectDialog(tmp_path)
    assert d.kind.itemText(1) == "Region template"
    assert d.root.text(0) == "World" and d.root.isExpanded()
    assert d.only.isChecked() and d.item("JP").isHidden() and not d.item("FR").isHidden()             # recipes only, at first
    d.only.setChecked(False)
    assert not d.item("JP").isHidden()
    picks = [i.code for i in d._pickable]
    assert len(d._item_of) < 400 and "GL" in picks and "FR" in picks and "US-IA" not in picks   # countries are made, their parts when opened
    japan, usa = d.item("JP"), d.item("US")
    assert not japan.flags() & Qt.ItemFlag.ItemIsUserCheckable and "No recipe" in japan.toolTip(0)
    assert usa.flags() & Qt.ItemFlag.ItemIsUserCheckable and "Recipe: Countries" in usa.toolTip(0)   # the basic country recipe; its states have their own
    assert japan.foreground(0).color() != usa.foreground(0).color()                                  # grey, and not grey
    assert usa.parent().isExpanded() and not usa.isExpanded() and not d.item("KE").parent().isExpanded()   # Africa: no recipe
    assert japan.childCount() == 0 and japan.childIndicatorPolicy() == japan.ChildIndicatorPolicy.ShowIndicator
    japan.setExpanded(True)
    assert japan.childCount() == len(japan.node["k"]) > 10                                          # its prefectures, made on opening

    d.search.setText("us-ia")                                                                       # by code: whole, or after the dash
    assert not d.item("US-IA").isHidden() and usa.isExpanded() and d.item("US-OH").isHidden() and japan.isHidden()
    d.search.setText("ia")
    assert not d.item("US-IA").isHidden() and not d.item("US-GA").isHidden()                         # IA as a code, Georgia by name
    d.search.setText("story")                                                                       # a county: no code, not tickable
    story = next(i for i in d._item_of.values() if i.node["n"] == "Story" and i.parent() is d.item("US-IA"))
    assert not story.isHidden() and story.code == "" and not story.flags() & Qt.ItemFlag.ItemIsUserCheckable
    d.search.setText("e")
    assert str(SHOWN_AT_MOST) in d.note.text().replace(",", "") and not d.note.isHidden()
    assert not d.item("FR").isHidden() and not d.item("US").isHidden()                              # countries before counties
    d.search.setText("")
    assert not d.item("US-OH").isHidden() and not usa.isExpanded() and d.note.isHidden()

    d.pick("US-IA", "US-MO")
    assert d.codes == ["US-IA", "US-MO"] and d.region == regions.US_STATES and d.states == ["IA", "MO"]
    d.item("NO-21").setCheckState(0, Qt.CheckState.Checked)                                         # another recipe: the states are unticked
    assert d.codes == ["NO-21"] and d.region == "Svalbard" and d.states == [] and d.ok.isEnabled()
    d.item("GL").setCheckState(0, Qt.CheckState.Checked)                                            # one at a time for a recipe of one place
    assert d.codes == ["GL"] and d.name.text() == "Greenland"
    d.only.setChecked(True)
    assert japan.isHidden() and not usa.isHidden() and not d.item("FR").isHidden() and not d.item("NO").isHidden() and d.item("NO-22").isHidden()     # Jan Mayen
    d.kind.setCurrentIndex(0)
    assert d.codes == [] and d.region is None and d.places_part.isHidden()
