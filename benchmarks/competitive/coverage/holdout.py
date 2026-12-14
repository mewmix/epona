"""Unmodified deterministic applications. Fixtures are constructed outside timed calls."""
import csv
import hashlib
import io
import json
import statistics
from collections import deque
from dataclasses import asdict, dataclass
from graphlib import TopologicalSorter

HOLDOUT = ("service", "rules", "dependencies", "settings", "wire", "text",
           "routes", "samples", "batches", "hashes")
OBJECTS = ("pyperf_richards", "pyperf_deltablue", "pyperf_float", "service",
           "nested", "mutate", "small", "polymorphic", "closure")


@dataclass
class Order:
    customer: int
    cents: int
    region: str

    def charge(self):
        return self.cents + self.cents // 8


class Exempt(Order):
    def charge(self):
        return self.cents


class Ledger:
    def __init__(self):
        self.open = {}

    def post(self, item):
        self.open[item.customer] = self.open.get(item.customer, 0) + item.charge()


def service(items):
    ledger = Ledger()
    for item in items:
        ledger.post(item)
    return sorted(ledger.open.items())


def rules(items):
    discounts = {}
    for row in items:
        if row.cents > 5000 and row.region != "south":
            discounts[row.region] = discounts.get(row.region, 0) + row.cents // 20
    return discounts


def dependencies(graph):
    return tuple(TopologicalSorter(graph).static_order())


def settings(docs):
    config = {}
    for document in docs:
        for key, value in json.loads(document).items():
            config.setdefault(key, {}).update(value)
    return config


def wire(items):
    return json.dumps([asdict(item) for item in items], separators=(",", ":"))


def text(source):
    return sorted({row["name"].strip().casefold() for row in csv.DictReader(io.StringIO(source))
                   if int(row["count"]) > 2})


def routes(graph):
    queue = deque([0])
    distances = {0: 0}
    while queue:
        current = queue.popleft()
        for target in graph[current]:
            if target not in distances:
                distances[target] = distances[current] + 1
                queue.append(target)
    return tuple(distances.values())


def samples(values):
    return statistics.median(values), statistics.variance(values), statistics.quantiles(values)


def batches(items):
    paid = (item for item in items if item.cents)
    amounts = (item.charge() for item in paid if item.region.startswith("n"))
    return sum(x for x in amounts if x % 3)


def hashes(chunks):
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(hashlib.blake2b(chunk).digest())
    return digest.hexdigest()


@dataclass
class Package:
    order: Order


def nested(rows):
    value = 0
    for row in rows:
        value += row.order.cents
    return value


def mutate(rows):
    account = Order(0, 0, "west")
    for row in rows:
        account.cents += row.cents
    return account.cents


def calls(rows):
    total = 0
    for row in rows:
        total += row.charge()
    return total


def factory(rate):
    def settle(rows):
        total = 0
        for item in rows:
            total += item.cents * rate
        return total
    return settle


def setup(name):
    n = 4096
    rows = [Order(i % 73, i * 997 % 11003, ("north", "east", "south")[i % 3]) for i in range(n)]
    if name == "dependencies":
        return dependencies, ({i: (i // 2, i - 1) for i in range(1, n)},)
    if name == "settings":
        return settings, ([json.dumps({str(i % 32): {str(i): i % 19}}) for i in range(n)],)
    if name == "text":
        return text, ("name,count\n" + "".join(f" Café {i % 517},{i % 7}\n" for i in range(n)),)
    if name == "routes":
        return routes, ({i: ((i + 1) % n, (i * 13 + 7) % n) for i in range(n)},)
    if name == "samples":
        return samples, ([item.cents / 100 for item in rows],)
    if name == "hashes":
        return hashes, ([str(i).encode() * 40 for i in range(n)],)
    if name == "nested":
        return nested, ([Package(row) for row in rows],)
    if name == "closure":
        return factory(3), (rows,)
    if name == "polymorphic":
        rows[::3] = [Exempt(**vars(r)) for r in rows[::3]]
    return (calls if name in ("small", "polymorphic") else globals()[name]), (rows,)
