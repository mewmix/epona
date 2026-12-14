"""Retain a hot code object across receiver churn and check exact object lifetimes."""
import gc
import json
import sys
import weakref

import epona


class Payload:
    pass


class Base:
    def read(self):
        return self.value


def consume(obj):
    return obj.read()


def run():
    payload = Payload()
    receivers = []
    classes = []
    refcounts = []
    with epona.install(enable_zig_jit=False, enable_tier1=False,
                       hot_threshold=2, enable_object_vm=True) as rt:
        for batch in range(100):
            cls = type("Receiver", (Base,), {})
            obj = cls()
            obj.value = payload
            receivers.append(weakref.ref(obj))
            classes.append(weakref.ref(cls))
            for i in range(2000):
                if i == 1000:
                    cls.read = lambda self: self.value
                assert consume(obj) is payload
            del obj, cls
            gc.collect()
            refcounts.append(sys.getrefcount(payload))
        stats = epona.hook.code_stats(consume.__code__)
        result = dict(calls=200000, hits=stats["hits"], compiles=rt.stats()["tier3"]["compile_triggers"],
                      min_refs=min(refcounts), max_refs=max(refcounts), live_instances=sum(
                          ref() is not None for ref in receivers),
                      live_classes=sum(ref() is not None for ref in classes))
        print(json.dumps(result))
        assert stats["hits"] > 0
        assert not result["live_instances"] and not result["live_classes"]
        assert min(refcounts) == max(refcounts) == 2


if __name__ == "__main__":
    run()
