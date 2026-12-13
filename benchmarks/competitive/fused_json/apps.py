"""Upstream entry points. Local responses only, no model inference or provider RPC."""
import json
from pathlib import Path
import sys
import tempfile

sys.path.append(str(Path(__file__).resolve().parents[1]/"json_feasibility"))
from workloads import setup, public

NAMES = ("requests-load","django-load","pyperf-load","web3","ape","fastapi","pydantic",
         "schema","transformers","langgraph","litellm","dspy","sglang","dbscan","statistics")
LLM = {"transformers","langgraph","litellm","dspy","sglang","vllm"}


def case(name):
    if name.endswith("-load"):
        fn,args,*_ = setup(name)
        return lambda: fn(*args)
    if name in LLM:
        sys.path.extend(("/tmp/fj-llm","/tmp/fj-extra","/tmp/fj-light","/tmp/fj-ipython","/tmp/fj-vllm"))
    records = [{"amount":i-250,"active":bool(i%3),"category":str(i%13)} for i in range(512)]
    tool = json.dumps({"records":records})
    if name=="web3":
        from web3.providers.base import JSONBaseProvider
        logs = [dict(address="0x"+"ab"*20,topics=["0x"+"ce"*32],data="0x"+f"{i:064x}",
                     blockNumber=hex(123456+i),logIndex=hex(i)) for i in range(1024)]
        raw = json.dumps({"jsonrpc":"2.0","id":1,"result":logs}).encode()
        return lambda: JSONBaseProvider.decode_rpc_response(raw)
    if name in ("ape","transformers"):
        tmp = tempfile.TemporaryDirectory()
        path = Path(tmp.name)/"config.json"
        if name=="ape":
            from ape.utils.misc import load_config
            path.write_text(json.dumps({"name":"demo","deployments":{"ethereum":{"local":[
                {"address":"0x"+f"{i:040x}","contract_type":"Token"} for i in range(512)]}}}))
            return lambda keep=tmp: load_config(path,expand_envars=False)
        from transformers import PretrainedConfig
        path.write_text(json.dumps(dict(hidden_size=768,num_hidden_layers=12,
                                        id2label={str(i):f"label-{i}" for i in range(1000)})))
        return lambda keep=tmp: PretrainedConfig.from_json_file(str(path)).id2label
    if name=="fastapi":
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        app = FastAPI()
        @app.post("/tool")
        def handle(body: dict):
            return len(body["records"])
        client = TestClient(app)
        return lambda: client.post("/tool",content=tool,headers={"content-type":"application/json"}).json()
    if name=="pydantic":
        from pydantic import TypeAdapter
        adapter = TypeAdapter(dict[str,list[dict]])
        return lambda: adapter.validate_json(tool)
    if name=="schema":
        from jsonschema import Draft202012Validator
        v = Draft202012Validator({"properties":{"records":{"items":{"required":["amount"]}}}})
        return lambda: v.is_valid(json.loads(tool))
    if name=="langgraph":
        from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
        decoder = JsonPlusSerializer()
        return lambda: decoder.loads_typed(("json",tool.encode()))
    if name=="litellm":
        from litellm.litellm_core_utils.realtime_streaming import RealTimeStreaming
        message = json.dumps(dict(type="session.created",event_id="event_1",session=dict(
            id="s1",object="realtime.session",model="gpt-realtime",instructions="Respond clearly. "*256,
            modalities=["text"],tools=[])))
        def store():
            rt = RealTimeStreaming(None,None,None)
            rt.store_message(message)
            return rt.messages
        return store
    if name=="dspy":
        import dspy
        signature = dspy.Signature("prompt -> records: list[dict]")
        adapter = dspy.JSONAdapter()
        return lambda: adapter.parse(signature,tool)
    if name=="sglang":
        from sglang.srt.function_call.step3_detector import parse_arguments
        return lambda: parse_arguments(tool)
    if name=="vllm":
        from vllm.entrypoints.openai.chat_completion.protocol import ChatCompletionRequest
        return lambda: ChatCompletionRequest.model_validate_json(tool)
    if name=="statistics":
        import statistics
        values = json.dumps(list(range(8192)))
        return lambda: statistics.variance(json.loads(values))
    if name=="dbscan":
        sys.path.append("/tmp/sl-alg")
        from machine_learning.dbscan import dbscan
        data = json.dumps([[(i//3)*8+j%7 for j in range(768)] for i in range(24)])
        return lambda: dbscan(json.loads(data),40,2)
    raise KeyError(name)
