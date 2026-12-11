import sys,os,time,json,hashlib,pathlib,resource,random,subprocess
P=pathlib.Path(__file__).parent
CASES={'json_medical_roundtrip':10,'json_survey_roundtrip':5,'requests_inventory':8,'jsonschema_medical':1,'pydantic_survey':4,'jinja_inventory':4,'networkx_digits':1,'pandas_report':5,'sqlalchemy_report':4,'pygments_source':1,'sklearn_digits':2,'html_extract':2}
def fixtures():
    import importlib.metadata as md,numpy as np
    from sklearn.datasets import load_breast_cancer,load_digits
    from sklearn.neighbors import kneighbors_graph
    from statsmodels.datasets import fair
    d=load_breast_cancer();(P/'medical.json').write_text(json.dumps([dict(zip(d.feature_names.tolist(),map(float,r)))|{'target':int(t)} for r,t in zip(d.data,d.target)]));(P/'survey.json').write_text(json.dumps(fair.load_pandas().data.to_dict('records')))
    d=load_digits();g=kneighbors_graph(d.data,8,mode='distance');g=g.maximum(g.T).tocoo();(P/'edges.json').write_text(json.dumps([(int(i),int(j),float(v)) for i,j,v in zip(g.row,g.col,g.data) if i<j]));np.savez(P/'digits.npz',X=d.data,y=d.target)
    (P/'inventory.json').write_text(json.dumps([{'name':d.metadata.get('Name',''),'version':d.version,'summary':d.metadata.get('Summary',''),'requires':d.requires or []} for d in sorted(md.distributions(),key=lambda d:d.metadata.get('Name','').lower())]))
def prepare(c):
    if c.startswith('json_'):
        s=(P/('medical.json' if 'medical' in c else 'survey.json')).read_text();return lambda:json.dumps(json.loads(s))
    if c=='requests_inventory':
        import requests
        r=requests.Response();r.status_code=200;r.encoding='utf8';r._content=(P/'inventory.json').read_bytes();return lambda:sorted((x['name'],x['version'],len(x['requires'])) for x in r.json())
    if c=='jsonschema_medical':
        from jsonschema import Draft202012Validator
        rows=json.loads((P/'medical.json').read_text());f={k:{'type':'integer' if k=='target' else 'number'} for k in rows[0]};v=Draft202012Validator({'type':'array','items':{'type':'object','properties':f,'required':list(f),'additionalProperties':False}})
        def work():v.validate(rows);return len(rows)
        return work
    if c=='pydantic_survey':
        from pydantic import create_model,TypeAdapter
        s=(P/'survey.json').read_bytes();m=create_model('Record',**{k:(float,...) for k in json.loads(s)[0]});a=TypeAdapter(list[m]);return lambda:a.dump_json(a.validate_json(s))
    if c in ('jinja_inventory','html_extract'):
        from jinja2 import Environment
        rows=json.loads((P/'inventory.json').read_text());t=Environment(autoescape=True).from_string('<table>{% for r in rows %}<tr><td>{{r.name}}</td><td>{{r.version}}</td><td>{{r.summary}}</td><td>{% for d in r.requires %}<span>{{d}}</span>{% endfor %}</td></tr>{% endfor %}</table>')
        if c=='jinja_inventory':return lambda:t.render(rows=rows)
        from bs4 import BeautifulSoup
        html=t.render(rows=rows);return lambda:[[td.get_text() for td in tr.find_all('td')] for tr in BeautifulSoup(html,'html.parser').find_all('tr')]
    if c=='networkx_digits':
        import networkx as nx
        g=nx.Graph();g.add_weighted_edges_from(json.loads((P/'edges.json').read_text()))
        def work():return [sorted((k,round(v,10)) for k,v in nx.betweenness_centrality(g,k=32,seed=42).items()),sorted(nx.triangles(g).items()),sorted((k,round(v,10)) for k,v in nx.single_source_dijkstra_path_length(g,0).items())]
        return work
    if c=='pandas_report':
        import pandas as pd,io
        s=(P/'survey.json').read_text();return lambda:pd.read_json(io.StringIO(s)).groupby(['rate_marriage','educ']).agg({'affairs':['count','mean','sum'],'age':'mean'}).to_json()
    if c=='sqlalchemy_report':
        import sqlalchemy as sa
        rows=json.loads((P/'survey.json').read_text());e=sa.create_engine('sqlite://');m=sa.MetaData();t=sa.Table('survey',m,*[sa.Column(k,sa.Float) for k in rows[0]]);m.create_all(e)
        with e.begin() as conn:conn.execute(t.insert(),rows)
        q=sa.select(t.c.rate_marriage,t.c.educ,sa.func.count(),sa.func.avg(t.c.affairs)).group_by(t.c.rate_marriage,t.c.educ).order_by(t.c.rate_marriage,t.c.educ)
        def work():
            with e.connect() as conn:return [tuple(r) for r in conn.execute(q)]
        return work
    if c=='pygments_source':
        import pygments,pygments.lexers,pygments.formatters
        src=[pathlib.Path(m.__file__).read_text() for m in (json,pathlib,random)];l=pygments.lexers.PythonLexer();f=pygments.formatters.HtmlFormatter();return lambda:[pygments.highlight(s,l,f) for s in src]
    if c=='sklearn_digits':
        import numpy as np
        from sklearn.linear_model import LogisticRegression
        from sklearn.model_selection import train_test_split
        from sklearn.preprocessing import StandardScaler
        from sklearn.pipeline import make_pipeline
        d=np.load(P/'digits.npz');x,xt,y,yt=train_test_split(d['X'],d['y'],test_size=.3,random_state=42,stratify=d['y'])
        def work():
            m=make_pipeline(StandardScaler(),LogisticRegression(max_iter=200,random_state=42));m.fit(x,y);return m.predict(xt).tolist()
        return work
    raise ValueError(c)
def digest(x):return hashlib.sha256(x if isinstance(x,bytes) else x.encode() if isinstance(x,str) else json.dumps(x,sort_keys=True,default=str).encode()).hexdigest()
def worker(mode,c):
    start=time.perf_counter_ns();work=prepare(c);ready=time.perf_counter_ns();rt=None
    if mode!='stock':
        import epona
        from epona.native_loader import CORE_AVAILABLE,HOOK_AVAILABLE
        assert CORE_AVAILABLE and HOOK_AVAILABLE
        rt=epona.install(enable_zig_jit=False,**{k:mode=='experimental' for k in ('enable_decimal_json','enable_scalar_evolution','enable_prepared_sequences')})
    installed=time.perf_counter_ns();out=work();first=time.perf_counter_ns();expected=digest(out)
    for _ in range(2):assert digest(work())==expected
    before=rt.stats() if rt else {};a=time.perf_counter_ns();cpu=time.process_time_ns()
    for _ in range(CASES[c]):out=work()
    wall=time.perf_counter_ns()-a;cpu=time.process_time_ns()-cpu;after=rt.stats() if rt else {};assert digest(out)==expected
    hits={t:after.get(t,{}).get(k,0)-before.get(t,{}).get(k,0) for t,k in [('tier1','hits'),('tier2','hits'),('tier3','native_hits')]}
    if rt:rt.uninstall()
    return dict(mode=mode,case=c,wall_ms=wall/1e6/CASES[c],cpu_ms=cpu/1e6/CASES[c],first_ms=(first-installed)/1e6,install_ms=(installed-ready)/1e6,setup_ms=(ready-start)/1e6,rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,hits=hits,kernel_hits=after.get('tier1',{}).get('by_kernel_hits',{}),tier2_hits=after.get('tier2',{}).get('by_schema_hits',{}),vm_compiled=after.get('tier3',{}).get('vm_compiled',0),jit_compiled=after.get('tier3',{}).get('zig_compiled',0),compile_ms=after.get('tier3',{}).get('total_compile_ms',0),digest=expected)
if __name__=='__main__':
    if sys.argv[1]=='worker':print(json.dumps(worker(*sys.argv[2:])));sys.exit()
    if sys.argv[1]=='fixtures':fixtures();sys.exit()
    samples=int(sys.argv[1]);cases=sys.argv[2:] or list(CASES);rng=random.Random(98412);rows=[];modes=['stock','default','experimental'];env=os.environ.copy();env.update(PYTHONPATH=str(P/'pkg'),OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1',PYTHONHASHSEED='0',EPONA_CACHE_DIR=str(P/'cache'));os.sched_setaffinity(0,{min(os.sched_getaffinity(0))})
    for c in cases:
        for block in range(samples):
            order=modes.copy();rng.shuffle(order)
            for mode in order:
                t=time.perf_counter_ns();p=subprocess.run([sys.executable,__file__,'worker',mode,c],env=env,text=True,capture_output=True,timeout=90);elapsed=(time.perf_counter_ns()-t)/1e6
                if p.returncode:r={'case':c,'mode':mode,'block':block,'error':p.stderr[-4000:],'process_ms':elapsed};print('ERROR',c,mode,p.stderr[-350:],flush=True)
                else:r=json.loads(p.stdout.splitlines()[-1]);r.update(block=block,process_ms=elapsed);print(c,block,mode,round(r['wall_ms'],3),r['hits'],flush=True)
                rows.append(r);pathlib.Path('/mnt/data/epona-independent-results.json').write_text(json.dumps(rows,indent=2))
    print('completed',len(rows),flush=True)
