"""Turn the private inbox into the test set: clean recipes, neutral photos, paperwork, cases.

Run it as `python eval/testset.py import-inbox`. Everything it reads and writes stays in
SHOTCHECK_PRIVATE_DIR/test-set (never in the repo).

Inbox shapes (every name is NN-CC-short-name.*, CC the country):
- .pdf  a printed recipe card. An AI copies it into fields (prompts/recipe-card-reader.v1.md),
        then code checks every name, amount and step sentence against the card's own text.
- .md   a recipe saved from the page's recipe data (title, servings, "Zutaten", "Zubereitung",
        "Photo:" address). Plain code reads it.
- .txt  line 1 the page address; optional lines PHOTO-FILE:, MENU-PHOTO-FILE:, MENU-LINK:,
        MENU-TITLE:, NOTE:. Notes go to the manifest only, never to an AI step.
- .jpg (.webp, .png)  the recipe page's dish photo; NN-CC-short-name-menu.jpg the menu card's
        photo of the same dish, a second case for the same recipe.

Reruns give the same result: AI answers come from the answer cache, photos already prepared
are skipped, and cases are only ever appended (each remembers its source file).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from engine.core import TestSet, recipe_text  # noqa: E402
from engine.llm import LLM, Image, Request, load_prompt  # noqa: E402

PHOTO_SUFFIXES = (".jpg", ".jpeg", ".webp", ".png")
COUNTRY_NAMES = {"DE": "Germany", "AT": "Austria", "CH": "Switzerland", "UK": "United Kingdom", "NL": "Netherlands",
                 "BE": "Belgium", "SE": "Sweden", "US": "United States"}
CARD_PROMPT_VERSION = "v1"
TRANSLATE_PROMPT_VERSION = "v1"

# ---------------------------------------------------------------- small helpers


def letters(s: str) -> str:
    """Only letters and digits, lower case: line breaks, hyphens at line ends, quotes and
    asterisks can't make a word-for-word check fail."""
    s = unicodedata.normalize("NFC", s.lower())
    return re.sub(r"[^0-9a-zäöüßéèàç]", "", s)


def slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower().replace("ß", "ss"))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def parse_amount(text: str) -> tuple[float | int | None, str]:
    """"400 g" -> (400, "g"); "½" -> (0.5, ""); "1,5 EL" -> (1.5, "EL"); "nach Geschmack" -> (None, "nach Geschmack")."""
    t = text.strip()
    if not t:
        return None, ""
    m = re.match(r"^([\d.,]+(?:/\d+)?|[½¼¾⅓⅔])\s*(.*)$", t)
    if not m:
        return None, t
    num, unit = m.group(1), m.group(2).strip()
    vulgar = {"½": 0.5, "¼": 0.25, "¾": 0.75, "⅓": 1 / 3, "⅔": 2 / 3}
    if num in vulgar:
        val: float = vulgar[num]
    elif "/" in num:
        val = float(Fraction(num.replace(",", ".")))
    else:
        val = float(num.replace(",", "."))
    return (int(val) if val == int(val) else round(val, 3)), unit


# ---------------------------------------------------------------- the inbox


@dataclass
class Source:
    stem: str  # NN-CC-short-name
    number: str
    country: str
    kind: str  # "pdf" or "md"
    path: Path
    sidecar: dict = field(default_factory=dict)
    photo: Path | None = None
    menu_photo: Path | None = None

    @property
    def version_id(self) -> str:
        return f"{self.country}-{self.number}-{slug(self.stem.split('-', 2)[2])}"


def read_sidecar(path: Path | None) -> dict:
    out: dict[str, Any] = {"page_url": "", "photo_file": "", "menu_photo_file": "", "menu_link": "", "menu_title": "",
                           "photo_url": "", "notes": []}
    if path is None or not path.exists():
        return out
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for i, line in enumerate(lines):
        s = line.strip()
        if i == 0 and s.startswith("http"):
            out["page_url"] = s
        elif i == 1 and s.startswith("http"):
            out["photo_url"] = s  # a pasted photo address (the older raw-file habit)
        key, _, val = s.partition(":")
        val = val.strip()
        if key == "PHOTO-FILE":
            out["photo_file"] = val.split(" ")[0]
        elif key == "MENU-PHOTO-FILE":
            out["menu_photo_file"] = val.split(" ")[0]
        elif key == "MENU-LINK":
            out["menu_link"] = val.split(" ")[0]
        elif key == "MENU-TITLE":
            out["menu_title"] = val
        elif key == "PHOTO-URL":
            out["photo_url"] = val
        elif key == "NOTE":
            out["notes"].append(val)
    return out


def scan_inbox(inbox: Path) -> list[Source]:
    """One Source per recipe file (.pdf or .md), with its sidecar and photos."""
    out = []
    for p in sorted(inbox.iterdir()):
        if p.suffix.lower() not in (".pdf", ".md") or p.name.startswith("."):
            continue
        m = re.match(r"^(\d+)-([A-Z]{2})-(.+)$", p.stem)
        if not m:
            continue
        stem = p.stem

        def find(name: str) -> Path | None:
            return next((inbox / f"{name}{s}" for s in PHOTO_SUFFIXES if (inbox / f"{name}{s}").exists()), None)

        txt = inbox / f"{stem}.txt"
        out.append(Source(stem, m.group(1), m.group(2), p.suffix.lower()[1:], p,
                          read_sidecar(txt if txt.exists() else None), find(stem), find(f"{stem}-menu")))
    return out


# ---------------------------------------------------------------- .md recipes (code only)

MD_UNIT = r"g|kg|ml|l|Stück|Esslöffel|Teelöffel|Prise|Prisen|Bund|Packung|Dose|Zehe|Zehen|EL|TL"
PANTRY_UNITS = ("Esslöffel", "Teelöffel", "EL", "TL", "nach Geschmack", "Prise", "Prisen")
STAR_VERBS = {"salzen": "Salz", "pfeffern": "Pfeffer", "zuckern": "Zucker", "ölen": "Öl"}


def parse_md(text: str) -> dict:
    """A page-data recipe: '# title', '- Servings: n', '- Photo: url', '## Zutaten ...' list,
    '## Zubereitung' numbered steps. Kitchen basics: amounts in spoons or 'to taste', or a
    name the steps mark with an asterisk (the page's own marker for 'from your kitchen')."""
    title = next((ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")), "")
    servings = int(re.search(r"^- Servings:\s*(\d+)", text, re.M).group(1)) if re.search(r"^- Servings:\s*(\d+)", text, re.M) else 2
    photo = re.search(r"^- Photo:\s*(\S+)", text, re.M)
    sections = re.split(r"^## ", text, flags=re.M)
    ing_block = next((s for s in sections if s.startswith("Zutaten")), "")
    step_block = next((s for s in sections if s.startswith("Zubereitung")), "")
    steps = [re.sub(r"\s+", " ", m.group(1)).strip() for m in re.finditer(r"^\d+\.\s+(.+)$", step_block, re.M)]
    starred = set()
    for w in re.findall(r"([A-Za-zÄÖÜäöüß-]+)\*", " ".join(steps)):
        starred.add(STAR_VERBS.get(w.lower(), w))
    starred_l = {w.lower() for w in starred}
    ingredients, pantry = [], []
    for line in ing_block.splitlines():
        if not line.startswith("- "):
            continue
        s = line[2:].strip()
        m = re.match(rf"^(?P<amt>[\d.,½¼¾⅓⅔/]+)\s+(?P<unit>{MD_UNIT})\s+(?P<name>.+)$", s)
        to_taste = re.match(r"^nach Geschmack\s+(?P<name>.+)$", s)
        if m:
            amount, _ = parse_amount(m.group("amt"))
            unit, name = m.group("unit"), m.group("name").strip()
        elif to_taste:
            amount, unit, name = None, "nach Geschmack", to_taste.group("name").strip()
        else:
            amount, unit, name = None, "", s
        if unit in PANTRY_UNITS or name.lower() in starred_l:
            pantry.append(name)
        else:
            ingredients.append({"name": name, "amount": amount, "unit": unit})
    names_l = [n.lower() for n in pantry + [i["name"] for i in ingredients]]
    for w in sorted(starred):
        if not any(n == w.lower() or n.endswith(w.lower()) for n in names_l):
            pantry.append(w)  # used from the kitchen but missing from the list
            names_l.append(w.lower())
    return {"title": title, "servings": servings, "ingredients": ingredients, "pantry": pantry, "steps": steps,
            "allergens": [], "photo_url": photo.group(1) if photo else ""}


# ---------------------------------------------------------------- .pdf recipe cards (AI copies, code checks)


def pdf_text(path: Path, layout: bool) -> str:
    args = ["pdftotext", "-enc", "UTF-8"] + (["-layout"] if layout else []) + [str(path), "-"]
    return subprocess.run(args, capture_output=True, check=True, text=True).stdout


CARD_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "subtitle": {"type": "string"},
        "servings_columns": {"type": "array", "items": {"type": "integer"}},
        "ingredients": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"},
            "amount_2": {"type": "string"}, "amount_3": {"type": "string"}, "amount_4": {"type": "string"},
            "allergen_numbers": {"type": "array", "items": {"type": "integer"}}},
            "required": ["name", "amount_2", "amount_3", "amount_4", "allergen_numbers"]}},
        "pantry": {"type": "array", "items": {"type": "string"}},
        "intro": {"type": "string"},
        "steps": {"type": "array", "items": {"type": "object", "properties": {
            "title": {"type": "string"}, "text": {"type": "string"}}, "required": ["title", "text"]}},
        "allergens": {"type": "array", "items": {"type": "string"}},
        "card_notes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "subtitle", "servings_columns", "ingredients", "pantry", "intro", "steps", "allergens", "card_notes"],
}


def card_shape_problems(card: Any) -> list[str]:
    if not isinstance(card, dict) or not card.get("ingredients") or not card.get("steps"):
        return ["the answer needs non-empty 'ingredients' and 'steps' lists"]
    return []


def card_request(llm: LLM, pdf: Path, layout: str) -> Request:
    return Request(
        purpose="recipe_card",
        model=llm.settings.model_recipe,
        prompt_name="recipe-card-reader",
        prompt_version=CARD_PROMPT_VERSION,
        system=load_prompt("recipe-card-reader", CARD_PROMPT_VERSION),
        parts=[Image(pdf.read_bytes(), "application/pdf", "medium", "recipe card"),
               "CARD TEXT (pdftotext -layout; columns sit side by side)\n" + layout],
        schema=CARD_SCHEMA,
        thinking="low",
        validate=card_shape_problems,
        retry_with_errors=True,
    )


# Newer cards print where a food comes from after its name ("Rübe FR | IT | PL", made-up): kept apart as origin.
ORIGIN_CODES = set("AR AT AU BE BG BR CA CH CI CL CN CO CR CY CZ DE DK DO EC EG ES ET FI FR GB GH GR GT HN HR HU ID IE IL IN "
                   "IR IS IT JP KE KR LK MA MG MX MY NI NL NO NZ PA PE PH PK PL PT PY RO RS RU SA SE SK SN TH TN TR TW TZ UA UG "
                   "UK US UY UZ VN ZA ZW".split())
ORIGIN_TAIL = re.compile(r"\s+((?:[A-Z]{2})(?:\s*\|\s*[A-Z]{2})*)\s*\|?\s*$")


def split_origin(name: str) -> tuple[str, list[str]]:
    m = ORIGIN_TAIL.search(name)
    if m:
        codes = [c.strip() for c in m.group(1).split("|")]
        # a list of two or more codes is always an origin list; a single code must be a known country
        if len(codes) >= 2 or (codes and codes[0] in ORIGIN_CODES):
            return name[:m.start()].strip(), codes
    return name.strip(), []


AMOUNT = re.compile(r"(?<![\w)])(?:\d+(?:[.,]\d+)?|[½¼¾⅓⅔])\s?(?:g|kg|ml|l|Stück|EL|TL)?(?:\*\*)?(?![\w)])")


def table_rows(layout: str) -> int:
    """How many rows the card's ingredient table has: lines with an amount in each of the
    3 columns, between the column header (2P 3P 4P) and the end of the table. Only the
    table's own width is read: the steps sit to its right on the same lines."""
    n, end = 0, None
    for line in layout.splitlines():
        if end is None:
            m = re.search(r"2P\s+3P\s+4P", line)
            if m:
                end = m.end() + 4
            continue
        if re.search(r"Beachte|Durchschnittliche|Nährwerte", line):
            break
        if len(AMOUNT.findall(line[:end])) >= 3:
            n += 1
    return n


def _words(text: str) -> list[str]:
    text = re.sub(r"-\n(?=[a-zäöüß])", "", text)  # a word split at a line end
    return [w for w in (letters(t) for t in text.split()) if w]


def found_in_order(sentence: str, words: list[str], first_at: dict[str, list[int]]) -> bool:
    """The sentence's words appear in the card's text in the same order, allowing other
    words in between: the text tool weaves two step columns together line by line, but an
    invented word still can't be found."""
    want = _words(sentence)
    if not want:
        return True
    window = 3 * len(want) + 30
    for start in first_at.get(want[0], []):
        j, k = 1, start + 1
        while j < len(want) and k < min(len(words), start + window):
            if words[k] == want[j]:
                j += 1
            k += 1
        if j == len(want):
            return True
    return False


def check_card(card: dict, raw: str, layout: str) -> list[str]:
    """Every name, 2-person amount, kitchen basic and step sentence must be on the card word
    for word (letters only); the table's row count must match. Returns what failed."""
    src = letters(raw) + "|" + letters(layout)
    words = _words(raw)
    first_at: dict[str, list[int]] = {}
    for i, w in enumerate(words):
        first_at.setdefault(w, []).append(i)
    warn = []
    for ing in card["ingredients"]:
        if letters(split_origin(ing["name"])[0]) not in src:
            warn.append(f"ingredient name not on the card: {ing['name']!r}")
        if ing["amount_2"] and letters(ing["amount_2"]) not in src:
            warn.append(f"2-person amount not on the card: {ing['name']!r} {ing['amount_2']!r}")
    for p in card["pantry"]:
        if letters(p) not in src:
            warn.append(f"kitchen basic not on the card: {p!r}")
    for i, st in enumerate(card["steps"], 1):
        for sent in re.split(r"(?<=[.!?])\s+", st["text"]):
            if len(letters(sent)) >= 12 and letters(sent) not in src and not found_in_order(sent, words, first_at):
                warn.append(f"step {i}: sentence not found word for word: {sent[:60]!r}")
    rows = table_rows(layout)
    if rows and rows != len(card["ingredients"]):
        warn.append(f"the card's table has {rows} rows with amounts, the copy has {len(card['ingredients'])} ingredients")
    if len(card["steps"]) < 3:
        warn.append(f"only {len(card['steps'])} steps")
    return warn


def recipe_from_card(card: dict) -> dict:
    cols = card.get("servings_columns") or [2, 3, 4]
    servings = 2 if 2 in cols else min(cols)
    ingredients = []
    for ing in card["ingredients"]:
        amount, unit = parse_amount((ing.get(f"amount_{servings}", "") or ing["amount_2"]).replace("*", ""))
        name, origin = split_origin(ing["name"])
        row = {"name": name, "amount": amount, "unit": unit,
               "amounts_by_servings": {k: ing[f"amount_{k}"] for k in ("2", "3", "4") if ing.get(f"amount_{k}")}}
        if origin:
            row["origin"] = origin
        if ing.get("allergen_numbers"):
            row["allergen_numbers"] = ing["allergen_numbers"]
        ingredients.append(row)
    title = card["title"].strip()
    if card.get("subtitle", "").strip():
        title = f"{title}, {card['subtitle'].strip()}"
    return {"title": title, "servings": servings, "servings_columns": cols, "ingredients": ingredients,
            "pantry": [p.strip().strip("*").strip() for p in card["pantry"] if p.strip().strip("*")],
            "intro": card.get("intro", ""), "steps": [s["text"].strip() for s in card["steps"]],
            "step_titles": [s["title"].strip() for s in card["steps"]], "allergens": card.get("allergens", []),
            "card_notes": card.get("card_notes", [])}


# ---------------------------------------------------------------- English copy for the person


def translate_request(llm: LLM, recipe: dict) -> Request:
    country = COUNTRY_NAMES.get(recipe.get("country", ""), recipe.get("country", ""))
    return Request(
        purpose="recipe_translate",
        model=llm.settings.model_recipe,
        prompt_name="recipe-translate",
        prompt_version=TRANSLATE_PROMPT_VERSION,
        system=load_prompt("recipe-translate", TRANSLATE_PROMPT_VERSION),
        parts=[f"Country name: {country}\n\n" + recipe_text(recipe)],
        schema={"type": "object", "properties": {"english": {"type": "string"}}, "required": ["english"]},
        thinking="low",
    )


# ---------------------------------------------------------------- photos


def card_photo(pdf: Path, dest: Path) -> bool:
    """The dish photo printed on the card: the largest JPEG on page 1 shaped like a photo."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["pdfimages", "-j", "-f", "1", "-l", "1", str(pdf), f"{tmp}/img"], check=True, capture_output=True)
        from PIL import Image as PILImage

        best, area = None, 0
        for p in Path(tmp).glob("img-*.jpg"):
            with PILImage.open(p) as im:
                w, h = im.size
            if w >= 800 and 1.2 <= w / h <= 1.8 and w * h > area:
                best, area = p, w * h
        if best is None:
            return False
        shutil.copyfile(best, dest)
        return True


def original_name(src: Source, role: str) -> str:
    """The photo's own file name from the paperwork, so the edit note and country can be read."""
    if role == "menu":
        name = src.sidecar.get("menu_photo_file")
    else:
        name = src.sidecar.get("photo_file") or Path(src.sidecar.get("photo_url") or "").name
        if not name and src.kind == "md":
            m = re.search(r"^- Photo:\s*(\S+)", src.path.read_text(encoding="utf-8"), re.M)
            name = Path(m.group(1)).name if m else ""
    return name or ("recipe-card-photo.jpg" if role == "card" else f"{src.stem}{'-menu' if role == 'menu' else ''}.jpg")


# ---------------------------------------------------------------- the import


def build_recipe(src: Source, card: dict | None) -> tuple[dict, list[str]]:
    if src.kind == "md":
        body = parse_md(src.path.read_text(encoding="utf-8"))
        body.pop("photo_url", None)
        warn = []
        if not body["ingredients"]:
            warn.append("no ingredients read")
    else:
        body = recipe_from_card(card)
        warn = []
    recipe = {"version_id": src.version_id, "country": src.country, **body,
              "source_file": f"inbox/{src.path.name}", "page_url": src.sidecar.get("page_url", "")}
    if not recipe["pantry"]:
        warn.append("no kitchen basics")
    if len(recipe["steps"]) < 3:
        warn.append("fewer than 3 steps")
    return recipe, warn


def trigger_for(paperwork_country: str | None, recipe_country: str) -> str:
    """A photo whose paperwork names another country is a moved photo; a regional set
    (DACH covers DE, AT and CH) or no country is the regular sweep."""
    if paperwork_country and len(paperwork_country) == 2 and paperwork_country != recipe_country:
        return "photo_moved_country"
    return "sweep"


def import_inbox(root: Path, llm: LLM | None = None, prepare_fn=None, log=print) -> dict:
    inbox = root / "inbox"
    sources = scan_inbox(inbox)
    log(f"inbox: {len(sources)} recipes ({sum(s.kind == 'pdf' for s in sources)} cards, {sum(s.kind == 'md' for s in sources)} page files), "
        f"{sum(bool(s.photo) for s in sources)} page photos, {sum(bool(s.menu_photo) for s in sources)} menu photos")

    # 1. recipes: cards read by the AI (cached), page files by code
    pdfs = [s for s in sources if s.kind == "pdf"]
    texts = {s.stem: (pdf_text(s.path, False), pdf_text(s.path, True)) for s in pdfs}
    cards: dict[str, Any] = {}
    cost = 0.0
    if pdfs:
        if llm is None:
            raise RuntimeError("reading recipe cards needs the AI (llm)")
        for s, res in zip(pdfs, llm.generate_many([card_request(llm, s.path, texts[s.stem][1]) for s in pdfs])):
            cards[s.stem] = res
    recipes, warnings = {}, {}
    for s in sources:
        res = cards.get(s.stem)
        if isinstance(res, Exception):
            warnings[s.stem] = [f"couldn't read the card: {res}"]
            continue
        card = res.parsed if res is not None else None
        if res is not None:
            cost += res.cost_usd
        recipe, warn = build_recipe(s, card)
        if card is not None:
            warn = check_card(card, *texts[s.stem]) + warn
        recipes[s.stem], warnings[s.stem] = recipe, warn

    # 2. an English copy for the person (the AI steps always read the original)
    order = [s for s in sources if s.stem in recipes]
    if llm is not None and order:
        for s, res in zip(order, llm.generate_many([translate_request(llm, recipes[s.stem]) for s in order])):
            if isinstance(res, Exception):
                warnings[s.stem].append(f"no English copy: {res}")
                continue
            cost += res.cost_usd
            recipes[s.stem]["english_for_reviewer"] = res.parsed["english"].strip()
    (root / "recipes").mkdir(parents=True, exist_ok=True)
    for s in order:
        (root / "recipes" / f"{s.version_id}.json").write_text(json.dumps(recipes[s.stem], ensure_ascii=False, indent=1) + "\n",
                                                               encoding="utf-8")

    # 3. photos into photos_original under the recipe's name and the photo's own name, then made neutral
    orig_dir = root / "photos_original"
    orig_dir.mkdir(parents=True, exist_ok=True)
    planned: list[tuple[Source, str, str]] = []  # (source, role, saved name)
    for s in order:
        for role, path in (("page", s.photo), ("menu", s.menu_photo)):
            stem = s.stem if role == "page" else f"{s.stem}-menu"
            if path is None and role == "page":
                name = f"{stem}__{original_name(s, 'card')}"
                if not (orig_dir / name).exists() and not (s.kind == "pdf" and card_photo(s.path, orig_dir / name)):
                    warnings[s.stem].append("no dish photo (no .jpg, none on the card); no case made")
                    continue
                planned.append((s, "page_card", name))
                continue
            if path is None:
                continue
            name = f"{stem}__{original_name(s, role)}"
            if not (orig_dir / name).exists():
                shutil.copyfile(path, orig_dir / name)
            planned.append((s, role, name))
    (prepare_fn or _prepare)(root)
    index = json.loads((root / "photos" / "index.json").read_text())

    # 4. paperwork: the page address and the country in the recipe's file name (never the notes)
    for s, role, name in planned:
        pid = index[name]["photo_id"]
        pw_file = root / "photos" / f"{pid}.paperwork.json"
        pw = json.loads(pw_file.read_text())
        pw.update({"page_url": s.sidecar.get("menu_link") if role == "menu" and s.sidecar.get("menu_link") else s.sidecar.get("page_url", ""),
                   "recipe_country_in_file_name": s.country})
        pw_file.write_text(json.dumps(pw, ensure_ascii=False, indent=1))

    # 5. cases: appended, never renumbered; each remembers its source photo
    ts = TestSet(root)
    data = json.loads(ts.cases_file.read_text()) if ts.cases_file.exists() else {"cases": []}
    have = {c.get("source") for c in data["cases"]}
    next_n = max([int(c["case_id"][1:]) for c in data["cases"] if re.fullmatch(r"C\d+", c["case_id"])] + [0]) + 1
    added = []
    for s, role, name in planned:
        source = f"inbox/{name.split('__')[0]}"
        if source in have:
            continue
        pid = index[name]["photo_id"]
        pw = json.loads((root / "photos" / f"{pid}.paperwork.json").read_text())
        case = {"case_id": f"C{next_n:02d}", "photo": pid, "target_version": s.version_id, "compare_versions": [],
                "trigger": trigger_for(pw.get("country"), s.country), "planted": False,
                "test_group": "TC-A2" if role == "menu" else "TC-A1", "source": source}
        data["cases"].append(case)
        added.append(case["case_id"])
        have.add(source)
        next_n += 1
    data["version"] = "v1"
    data["note"] = ("C01-C04: the first recipe's cases. From C05: one case per inbox photo "
                    "(import-inbox); test_group TC-A1 is the recipe-page photo, TC-A2 the menu photo.")
    ts.cases_file.write_text(json.dumps(data, ensure_ascii=False, indent=1))

    # 6. the manifest: what came from where, the notes, and every check that failed
    by_stem = {}
    for s, role, name in planned:
        by_stem.setdefault(s.stem, {})[role] = index[name]["photo_id"]
    manifest = {}
    for s in sources:
        r = recipes.get(s.stem)
        manifest[s.stem] = {
            "version_id": s.version_id, "kind": s.kind, "page_url": s.sidecar.get("page_url", ""),
            "menu_link": s.sidecar.get("menu_link", ""), "menu_title": s.sidecar.get("menu_title", ""),
            "notes": s.sidecar.get("notes", []), "photos": by_stem.get(s.stem, {}),
            "counts": {"ingredients": len(r["ingredients"]), "pantry": len(r["pantry"]), "steps": len(r["steps"]),
                       "servings": r["servings"]} if r else {},
            "checks_failed": warnings.get(s.stem, []),
        }
    (root / "inbox_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for stem, m in manifest.items():
        c = m["counts"]
        flag = f"  CHECK: {'; '.join(m['checks_failed'])}" if m["checks_failed"] else ""
        log(f"{stem}: {c.get('ingredients', 0)} ingredients, {c.get('pantry', 0)} basics, {c.get('steps', 0)} steps, "
            f"serves {c.get('servings', '?')}, photos {m['photos'] or 'NONE'}{flag}")
    log(f"cases added: {len(added)} ({', '.join(added[:3])}{' ...' if len(added) > 3 else ''}); "
        f"cases in all: {len(data['cases'])}; AI cost of these answers (first time, cache hits count the original): ${cost:.4f}")
    return {"recipes": len(recipes), "added": added, "manifest": manifest, "cost_usd": cost}


def _prepare(root: Path) -> None:
    from testset import prepare

    prepare(root)
