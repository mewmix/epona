"""A single deterministic local scenario shared by pytest and the standalone driver."""
import json
import os
from pathlib import Path
import time


def exercise(project, accounts):
    phases = {}
    start = time.perf_counter()

    def stamp(key):
        nonlocal start
        now = time.perf_counter()
        phases[key] = now-start
        start = now

    alice, bob = accounts[0], accounts[1]
    stamp("accounts")
    store = alice.deploy(project.Store)
    cash = alice.deploy(project.Cash)
    ticket = alice.deploy(project.Ticket)
    vault = alice.deploy(project.Vault, cash)
    stamp("deploy")
    ticket.transferFrom(alice, bob, 1, sender=alice)
    cash.approve(vault, 200, sender=alice)
    for i in range(1, 9):
        store.set(i, sender=alice)
    stamp("transactions")
    lots = [(i, [1, 2, 3, 4]) for i in range(12)]
    receipt = vault.fund(lots, sender=alice)
    stamp("deposit")
    events = list(receipt.decode_logs(vault.Credit))
    amounts = [(e.id, e.amount) for e in events if e.owner == alice.address]
    assert amounts == [(i, v) for i, vs in lots for v in vs]
    assert not receipt.failed
    stamp("events")
    raw = receipt.transaction.serialize_transaction()
    from eth_utils import keccak
    assert keccak(raw).hex() == str(receipt.txn_hash).removeprefix("0x")
    stamp("serialization")
    try:
        trace = type(receipt.trace).__name__
        if "Tester" not in trace:
            trace += ":" + str(len(list(receipt.trace.frames)))
    except (NotImplementedError, AttributeError) as exc:
        trace = type(exc).__name__
    stamp("trace")
    vault.withdraw(20, sender=alice)
    state = [store.value(), cash.balanceOf(alice), cash.balanceOf(vault), vault.deposits(alice),
             ticket.ownerOf(1) == bob.address, cash.allowance(alice, vault)]
    assert state == [8, 999900, 100, 100, True, 80]
    stamp("state")
    canonical = dict(state=state, credits=amounts, success=not receipt.failed, logs=len(receipt.logs),
                     calldata=bytes(receipt.transaction.data).hex(), value=int(receipt.transaction.value))
    Path(os.environ["FRONTIER_RESULT"]).write_text(json.dumps(dict(
        canonical=canonical, phases=phases, trace=trace, signed_bytes=len(raw), gas=receipt.gas_used)))
