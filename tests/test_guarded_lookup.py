import pytest

import epona


pytestmark = pytest.mark.skipif(
    not epona.HOOK_AVAILABLE or not hasattr(epona.hook, "_guarded_lookup_candidate"),
    reason="requires the CPython 3.12 guarded receiver backend",
)


class Record:
    def __init__(self, fields):
        self.fields = fields

    def lookup(self, key):
        return self.fields[key]


class Slots:
    __slots__ = ("fields",)

    def lookup(self, key):
        return self.fields[key]


MISS = object()
TRANSFORM = tuple


class Cache:
    def __init__(self, fields):
        self.fields = fields
        self.misses = []

    def lookup(self, key):
        result = self.fields.get(key, MISS)
        if result is not MISS:
            return result
        self.misses.append(key)
        return key


class Normalized(Record):
    def lookup(self, key):
        original = result = self.fields[key]
        if isinstance(result, TRANSFORM):
            result = str(result)
        if result is not original:
            self.fields[key] = result
        return result


class CachedRecord(Record):
    def __init__(self, fields, resolved):
        super().__init__(fields)
        self.resolved = resolved

    def lookup(self, key):
        result = self.resolved.get(key, MISS)
        if result is not MISS:
            return result
        original = result = self.fields[key]
        if isinstance(result, TRANSFORM):
            result = str(result)
        if result is not original:
            self.resolved[key] = result
        return result


@pytest.fixture
def runtime(tmp_path):
    with epona.install(enable_guarded_objects=True, enable_zig_jit=False,
                       admission_diagnostics=True, cache_dir=tmp_path) as active:
        yield active


def _warm(runtime, receiver, key, expected):
    for _ in range(24):
        assert receiver.lookup(key) is expected
    return _hits(runtime, type(receiver))


def _hits(runtime, receiver_type):
    return runtime.tier3.admission(receiver_type.lookup.__code__)["native_hits"]


def test_instance_dictionary_mutation_and_collision(runtime):
    value = object()
    record = Record({"name": value})
    assert _warm(runtime, record, "name", value) > 0
    record.fields["name"] = new_value = object()
    assert record.lookup("name") is new_value
    record.fields = {"name": value}
    assert record.lookup("name") is value
    assert vars(record)["fields"] is record.fields
    assert record.lookup("name") is value

    events = []

    class Collides:
        def __hash__(self):
            return hash("name")

        def __eq__(self, key):
            events.append(key)
            return key == "name"

    record.fields = {Collides(): value}
    before = _hits(runtime, Record)
    assert record.lookup("name") is value
    assert events == ["name"]
    assert _hits(runtime, Record) == before
    with pytest.raises(KeyError, match="absent"):
        record.lookup("absent")


def test_exact_slots_accept_tuple_indices_and_reject_foreign_descriptors(runtime, monkeypatch):
    record = Slots()
    value = object()
    record.fields = (value, None)
    assert _warm(runtime, record, -2, value) > 0
    with pytest.raises(IndexError):
        record.lookup(1 << 100)

    class Other:
        __slots__ = ("fields",)

    monkeypatch.setattr(Slots, "fields", Other.fields)
    with pytest.raises(TypeError, match="doesn't apply"):
        record.lookup(-2)


def test_property_replacement_and_subclass_use_python(runtime, monkeypatch):
    record = Record({"name": "original"})
    assert _warm(runtime, record, "name", "original") > 0

    class Subclass(Record):
        def __getattribute__(self, name):
            if name == "fields":
                return {"name": "subclass"}
            return super().__getattribute__(name)

    assert Subclass({}).lookup("name") == "subclass"
    effects = []

    def property_read(self):
        effects.append(self)
        return {"name": "property"}

    monkeypatch.setattr(Record, "fields", property(property_read), raising=False)
    assert record.lookup("name") == "property"
    assert effects == [record]


def test_builtin_get_return_and_effectful_miss(runtime, monkeypatch):
    value = object()
    cache = Cache({"name": value, "marked": MISS})
    assert _warm(runtime, cache, "name", value) > 0
    assert cache.lookup("missing") == "missing"
    assert cache.lookup("marked") == "marked"
    assert cache.misses == ["missing", "marked"]

    class Custom(dict):
        def get(self, name, default):
            cache.misses.append("custom")
            return value

    cache.fields = Custom()
    assert cache.lookup("name") is value
    assert cache.misses[-1:] == ["custom"]
    cache.fields = {"name": value}
    monkeypatch.setitem(globals(), "MISS", value)
    assert cache.lookup("name") == "name"
    assert cache.misses[-1:] == ["name"]


def test_immutable_binding_and_fallback_mutation(runtime, monkeypatch):
    value = "one"
    record = Normalized({"value": value, "sequence": (1, 2)})
    assert _warm(runtime, record, "value", value) > 0
    assert record.lookup("sequence") == "(1, 2)"
    assert record.fields["sequence"] == "(1, 2)"
    monkeypatch.setitem(globals(), "TRANSFORM", str)
    assert record.lookup("value") == "one"


def test_cached_and_direct_paths_can_share_one_native_entry(runtime):
    value = "scalar"
    cache = CachedRecord({"value": value, "convert": (1, 2)}, {"hit": object()})
    assert _warm(runtime, cache, "hit", cache.resolved["hit"]) > 0
    hits = _hits(runtime, CachedRecord)
    assert cache.lookup("value") is value
    assert _hits(runtime, CachedRecord) == hits + 1
    assert "value" not in cache.resolved
    result = cache.lookup("convert")
    assert result == "(1, 2)" and result is cache.resolved["convert"]
    assert _hits(runtime, CachedRecord) == hits + 1
    assert cache.lookup("convert") is result
    assert _hits(runtime, CachedRecord) == hits + 2


def test_exact_result_class_guard_detects_dynamic_class_descriptor(runtime, monkeypatch):
    class Payload:
        pass

    value = Payload()
    record = Normalized({"name": value})
    assert _warm(runtime, record, "name", value) > 0
    callbacks = []

    def pretend_tuple(self, name):
        if name == "__class__":
            callbacks.append(self)
            return tuple
        return object.__getattribute__(self, name)

    monkeypatch.setattr(Payload, "__getattribute__", pretend_tuple)
    assert type(record.lookup("name")) is str
    assert callbacks == [value]


def test_none_key_lookup_rejects_custom_collision_without_replay(runtime):
    value = object()
    record = CachedRecord({None: value, "name": "plain"}, {})
    assert _warm(runtime, record, None, value) > 0
    calls = []

    class CollidesWithNone:
        def __hash__(self):
            return hash(None)

        def __eq__(self, key):
            calls.append(key)
            return key is None

    record.fields = {CollidesWithNone(): value}
    before = _hits(runtime, CachedRecord)
    assert record.lookup(None) is value
    assert _hits(runtime, CachedRecord) == before
    assert calls == [None]
