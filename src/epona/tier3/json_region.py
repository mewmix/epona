"""Prove the whole parse-consume region, then reuse MomentIR and a schema arena."""
from epona.native_loader import GUARD_FALLBACK, core, hook
from epona.tier1 import json_backend
from epona.tier2.schema_arena import _json_projection
from epona.tier3.lifting import _field
from epona.tier3.moments import polynomial
from epona.tier3.prepared import _original_builtin
from epona.tier3.reductions import pending, reduction, verify


def match(code, args, namespace, builtins, *, mark=None):
    backend = json_backend._active
    if (not backend or not backend.valid() or len(args) not in (1,2)
            or code.co_names not in (("json","loads","sum"),("sum","json","loads"))):
        return None
    if mark:
        mark("backend_guard")
    parts = reduction(code,namespace,builtins,lifted=True)
    if mark:
        mark("normalize_bytecode")
    if not parts or not parts[2] or not parts[1]:
        return None
    if (len(namespace)+len(builtins)>8192 or
            any(type(k) is not str for d in (namespace,builtins) for k in d)
            or namespace.get("json") is not backend.module
            or not _original_builtin("sum", namespace.get("sum", builtins.get("sum")))):
        return None
    if mark:
        mark("bindings")
    _,body,child = parts
    if child.co_names or body[0].opname != "STORE_FAST" or len(body)>40:
        return None
    batch = len(args)==2
    condition = ""
    predicate = ()
    grouped = False
    jump = next((i for i,x in enumerate(body) if "JUMP" in x.opname),None)
    if jump is not None:
        cond = next((i for i in range(jump,len(body)) if body[i].opname=="LOAD_FAST"),None)
        if cond is None:
            return None
        grouped = batch and any(i.opname=="COMPARE_OP" for i in body[:jump])
        test = _field(body[:jump])
        if not test or not test[1]:
            return None
        predicate = test[1][1:]
        condition = " if "+test[4]+(" == q" if grouped else "")
        body = body[:1]+body[cond:]
    result = _field(body)
    if not result or not result[1]:
        return None
    _,field,term,name,access = result
    normalized = polynomial(term,name,grouped=grouped)
    if not normalized or normalized[0].cuts or normalized[2]:
        return None
    ir,text,_ = normalized
    if grouped and any(ir.projections[0][i] for i in (2,4,5)):
        return None
    expression = text.replace("v",access)
    source = "records" if batch else "json.loads(data)"
    total = f"sum({expression} for v in {source}{condition})"
    witness = (f"    records = json.loads(data)\n    return [{total} for q in queries]"
               if batch else f"    return {total}")
    parameters = "data, queries" if batch else "data"
    if mark:
        mark("field_and_polynomial")
    verified = verify(code,parameters,witness,json_import=None)
    if mark:
        mark("compile_and_verify_witness")
    if not verified:
        return None
    arena = _json_projection(field[1:],predicate,grouped=grouped)
    provider = hook._json_provider()
    op = 14 if grouped else 8
    flags = 1 if grouped else 0 if batch else 4
    coefficients = ir.lower()
    if mark:
        mark("arena_and_provider")

    def execute(data, queries=()):
        if pending(child) or not backend.valid():
            return GUARD_FALLBACK
        return core._aggregate_region(provider,(data,arena,True),queries,op,flags,coefficients)

    return execute, "group" if grouped else "moments"
