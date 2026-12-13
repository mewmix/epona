"""Small deterministic public API transactions. Each factory builds outside the call timer."""
import io
from pathlib import Path
import sys

PANELS = {
    "web": dict(django=15, flask=30, fastapi=8, starlette=10, jinja2=40, pydantic=30,
                jsonschema=8, marshmallow=30, orjson=200, yaml=3, cyaml=10),
    "data": dict(numpy=100, pandas=8, polars=20, scipy=15, networkx=8, sympy=3,
                 sklearn=10, openpyxl=3),
    "tools": dict(sqlalchemy=15, pytest=2, click=60, rich=8, pygments=15, bs4=8,
                  packaging=15, boto3=40, jmespath=30),
    "http": dict(requests=10, httpx=4, aiohttp=10),
}


def setup(name):
    rows = [dict(key=i, label=f"item-{i}", active=i%3 == 0) for i in range(96)]
    records = {"rows":rows}
    source = Path(__file__).with_name("engine.py").read_text()
    if name == "django":
        import django
        from django.conf import settings
        from django.db import connection, models
        from django.http import HttpResponse
        from django.template import Context, Engine
        from django.test import Client
        from django.urls import path, reverse

        settings.configure(ROOT_URLCONF=__name__, SECRET_KEY="local-test", ALLOWED_HOSTS=["testserver"],
                           DATABASES={"default":{"ENGINE":"django.db.backends.sqlite3","NAME":":memory:"}})
        django.setup()

        class Item(models.Model):
            label = models.CharField(max_length=32)

            class Meta:
                app_label = "fixture"

        with connection.schema_editor() as editor:
            editor.create_model(Item)
        Item.objects.bulk_create([Item(label=r["label"]) for r in rows])
        tmpl = Engine().from_string("{% for row in rows %}{{ row.label }} {% endfor %}")

        def page(request, offset):
            return HttpResponse(tmpl.render(Context({"rows": Item.objects.order_by("pk")[offset:]})))

        global urlpatterns
        urlpatterns = [path("list/<int:offset>/", page, name="page")]
        client = Client()
        return lambda: client.get(reverse("page", args=[4])).content
    if name == "flask":
        from flask import Flask, jsonify
        app = Flask(__name__)
        app.testing = True

        @app.get("/items/<int:offset>")
        def items(offset):
            return jsonify(rows[offset:])

        client = app.test_client()
        return lambda: client.get("/items/4").get_json()
    if name in ("fastapi", "starlette"):
        from starlette.testclient import TestClient
        if name == "fastapi":
            from fastapi import FastAPI, Depends
            from pydantic import BaseModel

            class Payload(BaseModel):
                key: int
                label: str
                active: bool

            app = FastAPI()

            @app.post("/items")
            def endpoint(data: list[Payload], offset: int = Depends(lambda: 2)):
                return data[offset:]

            client = TestClient(app)

            def request():
                app.openapi_schema = None
                response = client.post("/items", json=rows)
                response.raise_for_status()
                return sorted(app.openapi()["paths"]), response.json()
            return request
        from starlette.applications import Starlette
        from starlette.middleware import Middleware
        from starlette.middleware.gzip import GZipMiddleware
        from starlette.responses import JSONResponse
        from starlette.routing import Route

        async def page(request):
            return JSONResponse(rows[request.path_params["start"]:])

        client = TestClient(Starlette(routes=[Route("/items/{start:int}", page)],
                                     middleware=[Middleware(GZipMiddleware)]))
        return lambda: client.get("/items/2").json()
    if name == "jinja2":
        from jinja2 import Template
        text = "{% for row in rows if row.active %}{{row.label|upper}}{% endfor %}"
        template = Template(text)
        return lambda: (Template(text).render(records), template.render(records))
    if name == "pydantic":
        from pydantic import BaseModel

        class Row(BaseModel):
            key: int
            label: str
            active: bool

        class Page(BaseModel):
            rows: list[Row]

        return lambda: (Page.model_validate(records).model_dump_json(), Page.model_json_schema())
    if name == "jsonschema":
        from jsonschema import Draft202012Validator
        validator = Draft202012Validator({"type":"array", "items":{
            "type":"object","required":["key","label","active"],"additionalProperties":False,
            "properties":{"key":{"minimum":0,"type":"integer"}, "label":{"pattern":"^item-[0-9]+$"},
                          "active":{"type":"boolean"}}}})
        return lambda: list(validator.iter_errors(rows))
    if name == "marshmallow":
        from marshmallow import Schema, fields

        class Record(Schema):
            key = fields.Integer(required=True)
            label = fields.String(required=True)
            active = fields.Boolean()

        schema = Record(many=True)
        return lambda: schema.dump(schema.load(rows))
    if name == "orjson":
        import orjson
        return lambda: orjson.loads(orjson.dumps(records))
    if name in ("yaml","cyaml"):
        import yaml
        loader, dumper = ((yaml.CSafeLoader, yaml.CSafeDumper) if name == "cyaml"
                          else (yaml.SafeLoader, yaml.SafeDumper))
        return lambda: yaml.load(yaml.dump(records, Dumper=dumper), Loader=loader)
    if name == "numpy":
        import numpy as np
        values = np.arange(8192).reshape(64,-1)
        return lambda: (int((values**2).sum()), sum(int(x.sum()) for x in values))
    if name == "pandas":
        import pandas as pd
        frame = pd.DataFrame(rows*12).astype({"label":object})
        keys = pd.DataFrame(rows)[["key"]]

        def process():
            active = frame[frame.active].merge(keys,on="key")
            return active.groupby("label").key.sum().to_dict(), sum(r.key for r in active.itertuples())
        return process
    if name == "polars":
        import polars as pl
        frame = pl.DataFrame(rows*12)
        return lambda: frame.filter(pl.col("active")).group_by("label").agg(pl.col("key").sum()).sort("label").rows()
    if name == "scipy":
        from scipy import sparse, optimize
        matrix = sparse.diags([1.,2.,1.], [-1,0,1], shape=(300,300))
        return lambda: (float((matrix@matrix).sum()), round(optimize.minimize_scalar(lambda x:(x-7)**2).x, 6))
    if name == "networkx":
        import networkx as nx

        def graph():
            g = nx.watts_strogatz_graph(240, 8, 0.1, seed=53)
            return (round(nx.average_clustering(g), 8), len(list(nx.bfs_edges(g,0))),
                    sum(len(g[u].keys() & g[v].keys()) for u,v in g.edges()))
        return graph
    if name == "sympy":
        import sympy as sp
        x = sp.Symbol("x")
        expr = (x**2-1)/(x-1)
        return lambda: (str(sp.simplify(expr)), len(list(sp.preorder_traversal(expr))),
                        sp.Poly((x+2)**15, x).all_coeffs())
    if name == "sklearn":
        from sklearn.preprocessing import StandardScaler
        from sklearn.linear_model import LogisticRegression
        from sklearn.pipeline import make_pipeline
        x = [[i,i%7] for i in range(256)]
        y = [i>127 for i in range(256)]
        return lambda: make_pipeline(StandardScaler(),LogisticRegression()).fit(x,y).predict(x).tolist()
    if name == "openpyxl":
        from openpyxl import Workbook, load_workbook
        wb = Workbook()
        for row in rows:
            wb.active.append(list(row.values()))
        data = io.BytesIO()
        wb.save(data)

        def cells():
            book = load_workbook(io.BytesIO(data.getvalue()))
            for cell in book.active["A"]:
                cell.number_format = "0.00"
            book.save(io.BytesIO())
            return list(book.active.values)
        return cells
    if name == "sqlalchemy":
        import sqlalchemy as sa
        from sqlalchemy.orm import Session, declarative_base

        class Item(declarative_base()):
            __tablename__ = "items"
            key = sa.Column(sa.Integer,primary_key=True)
            label = sa.Column(sa.String)

        db = sa.create_engine("sqlite://")
        Item.metadata.create_all(db)
        with db.begin() as conn:
            conn.execute(sa.insert(Item), rows)

        def query():
            stmt = sa.select(Item).where(Item.key>4).order_by(Item.key)
            with Session(db) as session:
                return str(stmt.compile(db)), [r.label for r in session.scalars(stmt)]
        return query
    if name == "pytest":
        import pytest
        Path("test_rows.py").write_text(
            "import pytest\n@pytest.fixture\ndef seed(): return 7\n"
            "@pytest.mark.parametrize('i',range(24))\ndef test_add(seed,i): assert i+seed>i\n")

        def test():
            result = pytest.main(["-q", "test_rows.py"])
            assert result == 0
            return int(result)
        return test
    if name == "click":
        import click
        from click.testing import CliRunner

        @click.command()
        @click.option("--count",type=int)
        def greet(count):
            click.echo("hello"*count)

        return lambda: CliRunner().invoke(greet, ["--count","12"],catch_exceptions=False).output
    if name == "rich":
        from rich.console import Console
        from rich.syntax import Syntax
        from rich.table import Table

        def render():
            out = io.StringIO()
            console = Console(width=96, file=out, force_terminal=True, color_system="standard")
            table = Table("key","label")
            for row in rows[:20]:
                table.add_row(str(row["key"]),row["label"])
            console.print(table,Syntax(source,"python"))
            return out.getvalue()
        return render
    if name == "pygments":
        from pygments import highlight
        from pygments.lexers import PythonLexer
        from pygments.formatters import HtmlFormatter
        return lambda: highlight(source, PythonLexer(), HtmlFormatter())
    if name == "bs4":
        from bs4 import BeautifulSoup
        html = "".join(f'<div><a href="/{i}">{i}</a></div>' for i in range(96))
        return lambda: [e.text for e in BeautifulSoup(html,"html.parser").select("div > a[href]")]
    if name == "packaging":
        from packaging.requirements import Requirement
        from packaging.version import Version
        return lambda: [Version(f"2.{i}") in req.specifier and req.marker.evaluate({"python_version":"3.12"})
                        for i in range(40) for req in [Requirement('sample>=2.1,<3; python_version >= "3.11"')]]
    if name == "boto3":
        import boto3
        from botocore.serialize import create_serializer
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        from botocore.credentials import Credentials
        svc = boto3.Session()._session.get_service_model("dynamodb")
        serializer = create_serializer(svc.protocol)
        op = svc.operation_model("PutItem")
        signer = SigV4Auth(Credentials("fixture","fixture"),"dynamodb","us-east-1")

        def sign():
            data = serializer.serialize_to_request({"TableName":"demo","Item":{"id":{"S":"row"}}},op)
            req = AWSRequest(method="POST",url="https://example.invalid", data=data["body"])
            signer.add_auth(req)
            assert "Signature=" in req.headers["Authorization"]
            return data["body"], len(req.headers["Authorization"])
        return sign
    if name == "jmespath":
        import jmespath
        expr = jmespath.compile("rows[?active && key > `10`].label")
        return lambda: expr.search(records)
    if name in PANELS["http"]:
        return loopback(name)
    raise KeyError(name)


def loopback(name):
    import asyncio
    import threading
    from http.server import HTTPServer, BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    if name == "aiohttp":
        from aiohttp import web, ClientSession

        async def endpoint(request):
            return web.Response(text="ok")

        async def run():
            server = web.Server(endpoint)
            listener = await asyncio.get_running_loop().create_server(server, "127.0.0.1", 0)
            async with listener, ClientSession(trust_env=False) as client:
                async with client.get("http://127.0.0.1:%d/" % listener.sockets[0].getsockname()[1]) as resp:
                    return await resp.text()
        return lambda: asyncio.run(run())
    server = HTTPServer(("127.0.0.1",0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    if name == "requests":
        import requests
        session = requests.Session()
        session.trust_env = False
        return lambda: session.get(url, headers={"X-Test":"demo"}, cookies={"test":"1"}, timeout=5).text
    import httpx

    async def fetch():
        async with httpx.AsyncClient(trust_env=False) as client:
            return (await client.get(url)).text
    return lambda: (httpx.get(url,trust_env=False).text,asyncio.run(fetch()))
