"""Test-set tools. All data stays in SHOTCHECK_PRIVATE_DIR/test-set (never in the repo).

  python eval/testset.py fetch     download the photo address on line 2 of each pasted recipe file,
                                   one every 2 seconds, nothing else
  python eval/testset.py prepare   neutral photo names, metadata stripped, paperwork kept (Step 2)
  python eval/testset.py list      what's there
  python eval/testset.py import-inbox   the inbox (PDF cards, page .md files, photos, menu photos) into
                                   clean recipes, neutral photos, paperwork and one case per photo;
                                   reruns give the same result (eval/inbox.py says how)

Pasted recipe files: raw/NN-CC-short-name.txt; line 1 the page address, line 2 the main
photo's address, then the pasted page.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.parse
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine.config import load_settings  # noqa: E402
from engine.core import parse_paperwork, prepare_photo  # noqa: E402

USER_AGENT = "ShotCheck/0.1 (local research prototype)"
MAX_BYTES = 15 * 1024 * 1024
PAUSE_SECONDS = 2.0


def raw_files(root: Path) -> list[Path]:
    return sorted(p for p in (root / "raw").glob("*.txt") if not p.name.startswith("."))


def header(p: Path) -> tuple[str, str]:
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    page = lines[0].strip() if lines else ""
    photo = lines[1].strip() if len(lines) > 1 else ""
    return page, photo


def fetch(root: Path, client: httpx.Client | None = None, pause: float = PAUSE_SECONDS) -> None:
    """Download line 2 of each pasted file, one every 2 seconds. httpx carries its own
    certificate list (this laptop's Python.org build has none for urllib)."""
    out = root / "photos_original"
    out.mkdir(parents=True, exist_ok=True)
    client = client or httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True)
    first = True
    for p in raw_files(root):
        _, url = header(p)
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https"):
            print(f"{p.name}: line 2 isn't a photo address, skipped")
            continue
        name = Path(urllib.parse.unquote(parsed.path)).name or "photo.jpg"
        dest = out / f"{p.stem}__{name}"
        if dest.exists():
            print(f"{p.name}: already fetched")
            continue
        if not first:
            time.sleep(pause)
        first = False
        try:
            r = client.get(url)
            r.raise_for_status()
            data = r.content
        except Exception as e:  # noqa: BLE001
            print(f"{p.name}: couldn't fetch ({type(e).__name__}); save this one by hand")
            continue
        if len(data) > MAX_BYTES:
            print(f"{p.name}: bigger than 15 MB, skipped")
            continue
        if not r.headers.get("content-type", "image/").startswith("image/"):
            print(f"{p.name}: the address didn't return an image, skipped")
            continue
        dest.write_bytes(data)
        print(f"{p.name}: saved {len(data) // 1024} KB")


def prepare(root: Path) -> None:
    pattern_file = root / "paperwork_pattern.txt"
    pattern = pattern_file.read_text().strip() if pattern_file.exists() else None
    index_file = root / "photos" / "index.json"
    index = json.loads(index_file.read_text()) if index_file.exists() else {}
    taken = {v["photo_id"] for v in index.values()}
    for src in sorted((root / "photos_original").glob("*")):
        if src.name.startswith(".") or src.name in index:
            continue
        n = len(taken) + 1
        pid = f"photo_{n:04d}"
        taken.add(pid)
        stem, _, original = src.name.partition("__")
        prep = prepare_photo(src, root / "photos", pid, pattern)
        # read the photo's own original name, not the saved name that starts with the recipe file's name
        paperwork = dict(parse_paperwork(original or src.name, pattern), raw_file=stem)
        (root / "photos" / f"{pid}.paperwork.json").write_text(json.dumps(paperwork, ensure_ascii=False, indent=1))
        index[src.name] = {"photo_id": pid, "raw_file": stem, "width": prep.width, "height": prep.height}
        print(f"{src.name} -> {pid} ({prep.width}x{prep.height})")
    index_file.parent.mkdir(parents=True, exist_ok=True)
    index_file.write_text(json.dumps(index, ensure_ascii=False, indent=1))


def listing(root: Path) -> None:
    for p in raw_files(root):
        page, photo = header(p)
        print(f"{p.name}: page {'ok' if page.startswith('http') else 'MISSING'}, photo {'ok' if photo.startswith('http') else 'MISSING'}")
    print(f"photos fetched: {len(list((root / 'photos_original').glob('*')))}; prepared: {len(list((root / 'photos').glob('photo_*.jpg')))}")


def import_inbox_cmd(root: Path) -> None:
    from inbox import import_inbox

    from engine.llm import LLM

    import_inbox(root, LLM(load_settings()))


def main() -> int:
    s = load_settings()
    root = s.test_set_dir
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    {"fetch": fetch, "prepare": prepare, "list": listing, "import-inbox": import_inbox_cmd}[cmd](root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
