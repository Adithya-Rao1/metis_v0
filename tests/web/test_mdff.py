"""Force-field pickers on the MD prep form (web/js/mdff.js): catalog-driven selects, the pairing flag, values sent with Prepare."""

from test_mdaudit import _open, _prepare_body
from test_mdprep_a11y import _inspected


def test_defaults_are_the_standard_set_and_flagged_as_paired(make_page):
    pg = _open(make_page)
    assert [pg.input_value(f"#ff-{k}") for k in ("protein", "water", "ligand")] == ["ff14SB", "tip3p", "gaff2"]
    assert pg.inner_text("#ff-paired") == "yes"


def test_the_water_menu_lists_every_model_with_its_site_count(make_page):
    pg = _open(make_page)
    labels = pg.eval_on_selector_all("#ff-water option", "els => els.map(e => e.textContent)")
    assert "OPC (4-site)" in labels and "TIP3P (3-site)" in labels and len(labels) == 8


def test_an_unpaired_choice_is_flagged_and_all_three_are_sent(make_page):
    pg = _open(make_page)
    _inspected(pg)
    pg.select_option("#ff-protein", "ff19SB")
    assert pg.inner_text("#ff-paired") == "no"
    pg.select_option("#ff-water", "opc")
    assert pg.inner_text("#ff-paired") == "yes"
    pg.select_option("#ff-ligand", "gaff")
    body = _prepare_body(pg)
    assert (body["protein_ff"], body["water_model"], body["ligand_ff"]) == ("ff19SB", "opc", "gaff")
