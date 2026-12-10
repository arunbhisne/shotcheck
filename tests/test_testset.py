"""The test-set tools: only line 2 of each pasted file is fetched; neutral names. Made-up data."""

import io
import json
import sys
from pathlib import Path

import httpx
from PIL import Image as PILImage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from testset import fetch, prepare  # noqa: E402


def jpeg_bytes():
    b = io.BytesIO()
    PILImage.new("RGB", (30, 20), (10, 200, 30)).save(b, format="JPEG")
    return b.getvalue()


def test_fetch_only_line_two_then_prepare(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "01-XX-bowl.txt").write_text("https://example.test/recipe-page\nhttps://img.example.test/a/XX_Y99_bowl_remove_parsley_edit.jpg\npasted page...")
    (raw / "02-XX-soup.txt").write_text("https://example.test/other\nnot a link\n...")
    seen = []

    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(200, content=jpeg_bytes(), headers={"content-type": "image/jpeg"})

    fetch(tmp_path, client=httpx.Client(transport=httpx.MockTransport(handler)), pause=0)
    assert seen == ["https://img.example.test/a/XX_Y99_bowl_remove_parsley_edit.jpg"]  # never the recipe page
    (tmp_path / "paperwork_pattern.txt").write_text(r"^XX_Y(?P<year>\d+)_(?P<dish>[a-z]+)_(?P<note>.+)$")
    prepare(tmp_path)
    pw = json.loads((tmp_path / "photos" / "photo_0001.paperwork.json").read_text())
    assert pw["edit_note"] == "remove_parsley_edit" and pw["year"] == "99" and pw["raw_file"] == "01-XX-bowl"
    assert (tmp_path / "photos" / "photo_0001.jpg").exists()
    fetch(tmp_path, client=httpx.Client(transport=httpx.MockTransport(handler)), pause=0)
    assert len(seen) == 1  # already fetched: not asked again
