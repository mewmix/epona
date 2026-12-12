"""Filter a downloaded snapshot to the locked distributions."""
import hashlib
import json
from pathlib import Path
import sys

raw = Path(sys.argv[1]).read_bytes()
data = json.loads(raw)
names = {line.split("==")[0].lower() for lock in Path(__file__).with_name("locks").glob("*.txt")
         for line in lock.read_text().splitlines()}
counts = {row["project"]: row["download_count"] for row in data["rows"]}
print(json.dumps(dict(url="https://hugovk.github.io/top-pypi-packages/top-pypi-packages-30-days.json",
                      sha256=hashlib.sha256(raw).hexdigest(), last_update=data["last_update"],
                      source=data["source"], downloads_30d={n: counts.get(n) for n in sorted(names)}), indent=2))
