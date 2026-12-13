"""Copy only the transitive imports from the locked npm artifact."""
import os
from pathlib import Path
import re
import shutil

root = Path(os.environ["W"])
project = root / "fixture"
shutil.copytree(Path(__file__).with_name("project"), project)
vendor = project / "contracts/vendor"
source = root / "node_modules/@openzeppelin/contracts"


def copy(path):
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source / path.relative_to(vendor), path)
    for name in re.findall(r'import .*?"([^"]+)"', path.read_text()):
        copy((path.parent/name).resolve())


for standard in ("ERC20", "ERC721"):
    copy(vendor / f"token/{standard}/{standard}.sol")
