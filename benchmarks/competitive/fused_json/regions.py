"""Unmodified Python diagnostics. These are not upstream application results."""
import json


def total(data):
    return sum(row["amount"] for row in json.loads(data))


def squared_total(data):
    return sum(row["amount"] ** 2 for row in json.loads(data))


def filtered_total(data):
    return sum(row["amount"] for row in json.loads(data) if row["active"])


def grouped_total(data, queries):
    records = json.loads(data)
    return [sum(row["amount"] for row in records if row["category"] == q) for q in queries]


def distances(data, centers):
    points = json.loads(data)
    return [sum((p["value"] - q) ** 2 for p in points) for q in centers]
