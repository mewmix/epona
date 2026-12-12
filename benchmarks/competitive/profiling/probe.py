"""Positive control for profiling interference."""
import cProfile
import json
import sys
import engine
import epona

mode = sys.argv[1]
rt, _ = engine.start(mode)


def batch():
    for _ in range(5000):
        assert engine.probe(100) == 328350


def report():
    if mode == "cinder":
        return dict(compiled=rt.is_jit_compiled(engine.probe),enabled=rt.is_enabled())
    return epona.hook.code_stats(engine.probe.__code__)


batch()
data = {"mode":mode,"before":report()}
cProfile.Profile().runcall(batch)
data["after_profile"] = report()
sys.settrace(lambda *args: None)
batch()
sys.settrace(None)
data["after_trace"] = report()
mon = sys.monitoring
mon.use_tool_id(3, "frontier")
mon.register_callback(3, mon.events.PY_START, lambda *args:None)
mon.set_events(3,mon.events.PY_START)
batch()
mon.set_events(3,0)
mon.free_tool_id(3)
data["after_monitor"] = report()
batch()
data["after_resume"] = report()
print(json.dumps(data))
