"""CPU attribution on the installed, uninstrumented Ape portfolio script."""
import cProfile
import json
import pstats
import time
from pathlib import Path

import ape
from exercise import exercise


def main():
    project = ape.project
    assert project.Vault.contract_type.abi
    with ape.networks.parse_network_choice("ethereum:local:test"):
        profile = cProfile.Profile(time.process_time)
        profile.runcall(exercise, project, ape.accounts.test_accounts)
    stats = pstats.Stats(profile)
    rows = []
    for (source, line, name), (_, calls, own, tree, _) in stats.stats.items():
        source = source.split('site-packages/')[-1]
        rows.append([source, line, name, calls, own, tree])
    rows.sort(key=lambda row: -row[4])
    Path('profile.json').write_text(json.dumps(dict(cpu=stats.total_tt, functions=rows)))


if __name__ == "__main__":
    main()
