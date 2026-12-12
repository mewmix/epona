"""Activate before loading the installed eth-ape entry point."""
import sys
import time


def launch(task):
    phases = {}
    t = time.perf_counter()

    def stamp(label):
        nonlocal t
        now = time.perf_counter()
        phases[label] = now-t
        t = now

    if task == "script":
        import ape
        stamp("import")
        from ape.utils.basemodel import ManagerAccessMixin
        list(ManagerAccessMixin.plugin_manager.registered_plugins)
        stamp("plugins")
        project = ape.project
        assert project.config.name == "frontier"
        stamp("project_config")
        list(ape.compilers.registered_compilers)
        stamp("compilers")
        assert project.Vault.contract_type.abi
        stamp("artifact")
        from exercise import exercise
        with ape.networks.parse_network_choice("ethereum:local:test"):
            stamp("provider")
            exercise(project, ape.accounts.test_accounts)
        stamp("scenario_and_disconnect")
    else:
        from importlib.metadata import distribution
        entry = next(ep for ep in distribution("eth-ape").entry_points
                     if ep.group == "console_scripts" and ep.name == "ape")
        sys.argv = ["ape"] + {
            "help":["--help"], "compile":["compile"], "cached":["compile"],
            "collect":["test","--collect-only"], "test":["test"],
            "foundry":["test","--network","ethereum:local:foundry"],
        }[task]
        stamp("entry_lookup")
        cli = entry.load()
        stamp("import")
        try:
            cli()
        except SystemExit as exc:
            if exc.code:
                raise
        stamp("cli")
    return {"phases": phases}
