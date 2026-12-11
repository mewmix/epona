import argparse, cProfile, hashlib, importlib.metadata as md, io, itertools, json, os, pathlib, platform, pstats, random, statistics, subprocess, sys, sysconfig, time
SEED=20261211
POOL=['yaml','dateutil','openpyxl','pydantic','pillow','scipy','sympy','networkx','bs4','jinja2','sqlalchemy','packaging','sklearn','pandas','cryptography','rapidfuzz','pygments','babel']
CASES=random.Random(SEED).sample(POOL,12)+['graph_overlap_control']
DIST={'pillow':'Pillow','sklearn':'scikit-learn','graph_overlap_control':'networkx'}
def overlap(rows,pairs):
    return [len(rows[i] & rows[j]) for i,j in pairs]
def fixture(c):
    rng=random.Random(SEED);root=pathlib.Path(sysconfig.get_path('stdlib'))
    if c=='rapidfuzz':
        from rapidfuzz import process,fuzz
        choices=[f'{a} {i:04d}' for i in range(100) for a in ['solid state drive','usb storage adapter','external enclosure']];queries=[f'usb storag adapter {i:04d}' for i in range(30)]
        return lambda:[process.extract(q,choices,scorer=fuzz.WRatio,limit=3) for q in queries]
    if c=='pillow':
        from PIL import Image,ImageFilter
        im=Image.frombytes('RGB',(512,384),rng.randbytes(512*384*3));return lambda:im.resize((320,240),Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(2)).tobytes()
    if c=='pydantic':
        from pydantic import BaseModel
        class Reading(BaseModel):
            device:str;temperature:float;flags:list[int];active:bool
        data=[dict(device=f'd{i%64}',temperature=str(i/13),flags=[i%8,i%16],active=i%2==0) for i in range(1000)]
        return lambda:[Reading.model_validate(r).model_dump() for r in data]
    if c=='pygments':
        from pygments import highlight
        from pygments.lexers import PythonLexer
        from pygments.formatters import HtmlFormatter
        source=(root/'difflib.py').read_text();return lambda:highlight(source,PythonLexer(),HtmlFormatter())
    if c=='cryptography':
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        key=AESGCM(bytes(range(32)));nonce=bytes(12);data=key.encrypt(nonce,rng.randbytes(262144),None)
        return lambda:key.decrypt(nonce,data,None)
    if c=='packaging':
        from packaging.requirements import Requirement
        from packaging.version import Version
        reqs=[f'component{i%40}>=1.{i%8},<3.{i%6}; python_version >= "3.10"' for i in range(200)];vs=[Version(f'2.{i%8}.{i%17}') for i in range(200)]
        return lambda:[(r.name,r.specifier.contains(v),r.marker.evaluate()) for s,v in zip(reqs,vs) for r in [Requirement(s)]]
    if c=='sympy':
        import sympy as s
        x=s.Symbol('x');a=s.Poly(sum(rng.randrange(-50,50)*x**i for i in range(30)),x);b=s.Poly(sum(rng.randrange(-30,30)*x**i for i in range(25)),x);fs=[s.Poly(x*x+i*x+1,x) for i in range(1,11)]
        return lambda:[tuple(s.gcd(a*f,b*f).all_coeffs()) for f in fs]
    if c=='sqlalchemy':
        import sqlalchemy as s
        eng=s.create_engine('sqlite:///:memory:');meta=s.MetaData();tab=s.Table('reading',meta,s.Column('device',s.Integer),s.Column('temp',s.Float));meta.create_all(eng)
        with eng.begin() as conn:conn.execute(tab.insert(),[dict(device=i%64,temp=i/19) for i in range(10000)])
        conn=eng.connect();stmt=s.select(tab.c.device,s.func.avg(tab.c.temp),s.func.count()).group_by(tab.c.device).order_by(tab.c.device)
        return lambda:[tuple(r) for r in conn.execute(stmt)]
    if c=='sklearn':
        from sklearn.feature_extraction.text import TfidfVectorizer
        text=(root/'argparse.py').read_text();docs=[text[i:i+800] for i in range(0,len(text),800)]
        def work():
            a=TfidfVectorizer(ngram_range=(1,2),min_df=2).fit_transform(docs);return (a.shape,a.data.tobytes(),a.indices.tobytes(),a.indptr.tobytes())
        return work
    if c=='openpyxl':
        from openpyxl import Workbook,load_workbook
        w=Workbook()
        for i in range(300):w.active.append([i,f'device-{i%64}',i/8,i%2==0])
        buf=io.BytesIO();w.save(buf);raw=buf.getvalue();w.close()
        def work():
            w=load_workbook(io.BytesIO(raw),read_only=True,data_only=True)
            try:return list(w.active.values)
            finally:w.close()
        return work
    if c=='babel':
        from babel.numbers import format_currency,format_decimal
        return lambda:[(format_currency(i/13,'EUR',locale=l),format_decimal(i/7,locale=l)) for i in range(50) for l in ('en_US','de_DE','fr_FR','ja_JP')]
    if c=='networkx':
        import networkx as nx
        g=nx.les_miserables_graph();pairs=list(nx.non_edges(g));return lambda:list(nx.jaccard_coefficient(g,pairs))
    if c=='graph_overlap_control':
        import networkx as nx,tokenize
        paths=sorted(root.glob('*.py'),key=lambda p:(-p.stat().st_size,p.name))[:96];g=nx.Graph()
        for i,p in enumerate(paths):g.add_edges_from((i,t.string) for t in tokenize.tokenize(io.BytesIO(p.read_bytes()).readline) if t.type==tokenize.NAME)
        rows=[set(g[i]) for i in range(len(paths))];pairs=list(itertools.combinations(range(len(rows)),2));return lambda:overlap(rows,pairs)
    raise ValueError(c)
def digest(x):return hashlib.sha256(x if isinstance(x,bytes) else repr(x).encode()).hexdigest()
def counts(s):return {t:s.get(t,{}).get(k,0) for t,k in [('tier1','hits'),('tier2','hits'),('tier3','native_hits')]}
def worker(c,m,profile):
    start=time.perf_counter();rt=None;version=None
    if m!='stock':
        import epona
        version=md.version('epona');assert epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE
        rt=epona.install(enable_zig_jit=False,enable_disk_cache=False,enable_decimal_json=m=='experimental',enable_scalar_evolution=m=='experimental',enable_prepared_sequences=m=='experimental')
    install=(time.perf_counter()-start)*1000;start=time.perf_counter();f=fixture(c);setup=(time.perf_counter()-start)*1000
    start=time.perf_counter();out=f();first=(time.perf_counter()-start)*1000;expected=digest(out)
    for _ in range(17):out=f()
    assert digest(out)==expected
    before=rt.stats() if rt else {};n=max(3,min(100,int(75/max(first,.01))));t=time.perf_counter_ns();cpu=time.process_time_ns()
    for _ in range(n):out=f()
    ms=(time.perf_counter_ns()-t)/1e6/n;cpu_ms=(time.process_time_ns()-cpu)/1e6/n;after=rt.stats() if rt else {};assert digest(out)==expected
    r=dict(case=c,mode=m,version=version,library_version=md.version(DIST.get(c,c)),install_ms=install,setup_ms=setup,first_ms=first,n=n,ms=ms,cpu_ms=cpu_ms,digest=expected,hits={k:v-counts(before)[k] for k,v in counts(after).items()},telemetry=after)
    if profile:
        p=cProfile.Profile();p.enable();out=f();p.disable();assert digest(out)==expected;s=pstats.Stats(p);r.update(profile_calls=s.total_calls,profile_ms=s.total_tt*1000,top=[(str(k),v[1],v[2],v[3]) for k,v in sorted(s.stats.items(),key=lambda kv:kv[1][2],reverse=True)[:10]])
    if rt:rt.uninstall()
    print(json.dumps(r,default=str))
def main():
    p=argparse.ArgumentParser();p.add_argument('--rounds',type=int,default=3);p.add_argument('--experimental',action='store_true');p.add_argument('--output',default='epona-random-library-results.json');p.add_argument('cases',nargs='*');a=p.parse_args()
    if hasattr(os,'sched_setaffinity'):os.sched_setaffinity(0,{min(os.sched_getaffinity(0))})
    env=os.environ.copy();env.update(PYTHONHASHSEED='0',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1',NUMEXPR_NUM_THREADS='1');rng=random.Random(SEED);rows=[];cases=a.cases or CASES;meta=dict(seed=SEED,python=sys.version,platform=platform.platform(),processor=platform.processor(),cases=cases,rounds=a.rounds,rows=rows)
    for c in cases:
        for i in range(a.rounds):
            modes=['stock','default']+(['experimental'] if a.experimental else []);rng.shuffle(modes)
            for m in modes:
                t=time.perf_counter();proc=subprocess.run([sys.executable,__file__,'worker',c,m,str(int(i==0))],capture_output=True,text=True,env=env,timeout=90);elapsed=(time.perf_counter()-t)*1000
                r=json.loads(proc.stdout.splitlines()[-1]) if proc.returncode==0 else dict(case=c,mode=m,error=proc.stderr[-3000:]);r.update(round=i,worker_total_ms=elapsed);rows.append(r);print(c,m,round(r.get('ms',0),3),r.get('hits',r.get('error')),flush=True);pathlib.Path(a.output).write_text(json.dumps(meta,indent=2,default=str))
        good=[r for r in rows if r['case']==c and 'error' not in r];print('PARITY',c,len({r['digest'] for r in good})==1,len(good),flush=True)
if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='worker':worker(sys.argv[2],sys.argv[3],sys.argv[4]=='1')
    else:main()
