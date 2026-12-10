"""The inbox import (eval/inbox.py): page files, card checks, photos, cases. Made-up data, fake AI."""

import io
import json
import sys
from pathlib import Path

from PIL import Image as PILImage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from inbox import (  # noqa: E402
    _words, check_card, found_in_order, import_inbox, parse_amount, parse_md, split_origin, table_rows, trigger_for,
)

from engine.config import Settings  # noqa: E402
from engine.llm import LLM  # noqa: E402

MD = """# Made-up Lentil Bowl with Carrots

- Source: https://example.test/lentil-bowl
- Servings: 2
- Photo: https://img.example.test/XX_Y99_bowl_remove_parsley_edit.jpg

## Zutaten (für 2 Personen)

- 150 g Linsen
- 1 Stück Karotte
- 20 ml Sesamöl
- 400 ml Wasser
- 1 Esslöffel Öl
- nach Geschmack Salz

## Zubereitung

1. Linsen in 400 ml heißem Wasser* kochen. Karotte schneiden.
2. In einer Pfanne Öl* und Sesamöl erhitzen. Karotte salzen* und pfeffern*.
3. Alles auf Teller verteilen. Guten Appetit!
"""


def test_md_page_file_splits_box_food_from_kitchen_basics():
    r = parse_md(MD)
    assert r["title"] == "Made-up Lentil Bowl with Carrots" and r["servings"] == 2 and len(r["steps"]) == 3
    assert [i["name"] for i in r["ingredients"]] == ["Linsen", "Karotte", "Sesamöl"]  # sesame oil is delivered: never "ends with Öl"
    assert r["ingredients"][0] == {"name": "Linsen", "amount": 150, "unit": "g"}
    # spoons, "to taste" and starred names are basics; a starred word missing from the list is added (Pfeffer)
    assert r["pantry"] == ["Wasser", "Öl", "Salz", "Pfeffer"]


def test_amounts_and_origin_codes():
    assert parse_amount("400 g") == (400, "g") and parse_amount("½") == (0.5, "") and parse_amount("1,5 EL") == (1.5, "EL")
    assert split_origin("Rübe FR | IT | PL") == ("Rübe", ["FR", "IT", "PL"])
    assert split_origin("Knoblauchzehe ES") == ("Knoblauchzehe", ["ES"])
    assert split_origin("Gewürzmischung „Kräuterzauber“") == ("Gewürzmischung „Kräuterzauber“", [])  # not a country list


def test_card_check_allows_woven_columns_but_not_invented_words():
    # the text tool weaves two step columns together line by line
    raw = "Linsen in einem Topf Karotte in feine\nkochen, bis sie weich sind. Streifen schneiden."
    words = _words(raw)
    first = {}
    for i, w in enumerate(words):
        first.setdefault(w, []).append(i)
    assert found_in_order("Linsen in einem Topf kochen, bis sie weich sind.", words, first)
    assert found_in_order("Karotte in feine Streifen schneiden.", words, first)
    assert not found_in_order("Linsen in einem Topf mit Sahne kochen.", words, first)


def test_card_check_names_amounts_and_table_rows():
    layout = ("Zutaten 2 – 4 Personen    2P     3P     4P      Heize den Ofen vor.\n"
              "Linsen 7)              150 g  225 g  300 g     Linsen kochen.\n"
              "Karotte DE | NL          1      2      2\n"
              "**Beachte die benötigte Menge.\n")
    card = {"ingredients": [{"name": "Linsen", "amount_2": "150 g"}, {"name": "Karotte DE | NL", "amount_2": "1"},
                            {"name": "Erbsen", "amount_2": "80 g"}],
            "pantry": ["Salz"], "steps": [{"title": "", "text": "Heize den Ofen vor."}] * 3}
    assert table_rows(layout) == 2
    warn = check_card(card, layout + "\nSalz*", layout)
    assert any("Erbsen" in w for w in warn) and any("80 g" in w for w in warn)  # invented row: caught
    assert not any("Karotte" in w for w in warn)  # origin codes don't count against the name
    assert any("table has 2 rows" in w for w in warn)


def test_trigger_from_paperwork_country():
    assert trigger_for("UK", "DE") == "photo_moved_country"
    assert trigger_for("DACH", "DE") == "sweep" and trigger_for(None, "DE") == "sweep" and trigger_for("DE", "DE") == "sweep"


class FakeTranslate:
    def __init__(self):
        self.calls = 0

    def send(self, req, extra_text=None):
        assert req.purpose == "recipe_translate"
        self.calls += 1
        return json.dumps({"english": "Made-up Lentil Bowl (English)"}), {"prompt_token_count": 500, "candidates_token_count": 100}


def jpeg(path: Path, size=(60, 40)):
    b = io.BytesIO()
    PILImage.new("RGB", size, (200, 120, 40)).save(b, format="JPEG")
    path.write_bytes(b.getvalue())


def test_import_inbox_end_to_end_and_reruns_give_the_same_result(tmp_path):
    root = tmp_path / "test-set"
    inbox = root / "inbox"
    inbox.mkdir(parents=True)
    (inbox / "07-XX-lentil-bowl.md").write_text(MD)
    (inbox / "07-XX-lentil-bowl.txt").write_text(
        "https://example.test/lentil-bowl\nMENU-PHOTO-FILE: XX_Y98_bowl_menu.jpg (menu card)\nNOTE: the dip looks pink\n")
    jpeg(inbox / "07-XX-lentil-bowl.jpg")
    jpeg(inbox / "07-XX-lentil-bowl-menu.jpg")
    (root / "paperwork_pattern.txt").write_text(r"^XX_Y(?P<year>\d+)_bowl(?:_(?P<note>.+))?$" + "\n")
    (root / "cases.json").write_text(json.dumps({"version": "v0", "cases": [
        {"case_id": "C01", "photo": "photo_0001", "target_version": "OLD", "compare_versions": [], "trigger": "sweep", "planted": False}]}))
    (root / "photos").mkdir()
    (root / "photos" / "index.json").write_text(json.dumps({"old.jpg": {"photo_id": "photo_0001", "raw_file": "old"}}))
    fake = FakeTranslate()
    s = Settings(project="t", location="global", private_dir=tmp_path, budget_usd=10, model_vision="gemini-4-carbon",
                 model_recipe="gemini-4-carbon", model_head_qa="gemini-4-hydrogen")
    out = import_inbox(root, LLM(s, transport=fake), log=lambda *_: None)

    recipe = json.loads((root / "recipes" / "XX-07-lentil-bowl.json").read_text())
    assert recipe["english_for_reviewer"] == "Made-up Lentil Bowl (English)" and recipe["page_url"] == "https://example.test/lentil-bowl"
    cases = json.loads((root / "cases.json").read_text())["cases"]
    assert [c["case_id"] for c in cases] == ["C01", "C02", "C03"]  # the old case stays; new ones are appended
    new = {c["test_group"]: c for c in cases[1:]}
    assert new["TC-A1"]["target_version"] == new["TC-A2"]["target_version"] == "XX-07-lentil-bowl"
    menu_pw = json.loads((root / "photos" / f"{new['TC-A2']['photo']}.paperwork.json").read_text())
    page_pw = json.loads((root / "photos" / f"{new['TC-A1']['photo']}.paperwork.json").read_text())
    assert menu_pw["original_name"] == "XX_Y98_bowl_menu.jpg" and menu_pw["edit_note"] == "menu"
    assert page_pw["edit_note"] == "remove_parsley_edit"  # from the page file's Photo: address
    assert "notes" not in menu_pw and "the dip looks pink" not in json.dumps(menu_pw)  # notes never reach paperwork
    manifest = json.loads((root / "inbox_manifest.json").read_text())
    assert manifest["07-XX-lentil-bowl"]["notes"] == ["the dip looks pink"]

    before = {p.name: p.read_bytes() for p in list((root / "recipes").glob("*")) + list((root / "photos").glob("*")) + [root / "cases.json"]}
    out2 = import_inbox(root, LLM(s, transport=fake), log=lambda *_: None)
    after = {p.name: p.read_bytes() for p in list((root / "recipes").glob("*")) + list((root / "photos").glob("*")) + [root / "cases.json"]}
    assert out2["added"] == [] and before == after and fake.calls == 1  # the second run used the answer cache
    assert out["added"] == ["C02", "C03"]
