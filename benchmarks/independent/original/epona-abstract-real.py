import ast, cProfile, difflib, hashlib, importlib.metadata as md, json, os, pathlib, pstats, random, statistics, subprocess, sys, time
CASES={'source_ast':2,'dependency_constraints':2,'source_diff':3,'source_byte_scan':3,'package_topology':3,'historical_autocorrelation':5,'clinical_gradient':3,'literary_flow':4,'economic_regression':4}

def dot(xs,ys):
    total=0.0
    for x,y in zip(xs,ys): total+=x*y
    return total

def count_byte(data,needle):
    total=0
    for b in data:
        if b==needle: total+=1
    return total

def prepare(case):
    if case in ('source_ast','source_byte_scan'):
        root=pathlib.Path(ast.__file__).parent
        files=[(name,(root/name).read_bytes()) for name in ['ast.py','dis.py','inspect.py','argparse.py','dataclasses.py','typing.py','difflib.py','functools.py']]
        def scan():return [(name,tuple(count_byte(data,n) for n in (10,32,35,40,41,58))) for name,data in files]
        def parse():
            out=[]
            for name,data in files:
                counts={}
                for node in ast.walk(ast.parse(data,filename=name)):
                    kind=type(node).__name__;counts[kind]=counts.get(kind,0)+1
                out.append((name,sorted(counts.items())))
            return out
        return scan if case=='source_byte_scan' else parse,{'files':len(files),'bytes':sum(len(b) for _,b in files)}
    if case in ('dependency_constraints','package_topology'):
        from packaging.requirements import Requirement
        from packaging.utils import canonicalize_name
        from packaging.markers import default_environment
        dists=sorted(md.distributions(),key=lambda d:canonicalize_name(d.metadata['Name'] or ''))
        versions={canonicalize_name(d.metadata['Name']):d.version for d in dists if d.metadata['Name'] and canonicalize_name(d.metadata['Name'])!='epona'}
        reqs=[(canonicalize_name(d.metadata['Name']),r) for d in dists if d.metadata['Name'] and canonicalize_name(d.metadata['Name'])!='epona' for r in (d.requires or [])]
        env=default_environment();env['extra']=''
        if case=='dependency_constraints':
            def work():
                out=[]
                for owner,raw in reqs:
                    req=Requirement(raw)
                    if req.marker and not req.marker.evaluate(env):continue
                    name=canonicalize_name(req.name);version=versions.get(name)
                    out.append((owner,str(req),version,version is not None and req.specifier.contains(version,prereleases=True)))
                return sorted(out)
            return work,{'distributions':len(versions),'requirement_strings':len(reqs)}
        import networkx as nx
        graph=nx.DiGraph();graph.add_nodes_from(sorted(versions))
        for owner,raw in reqs:
            req=Requirement(raw);name=canonicalize_name(req.name)
            if name in versions and (not req.marker or req.marker.evaluate(env)):graph.add_edge(owner,name)
        def work():return sorted(tuple(sorted(c)) for c in nx.strongly_connected_components(graph)),nx.dag_longest_path_length(nx.condensation(graph)),sorted((n,len(nx.descendants(graph,n))) for n in graph)
        return work,{'nodes':len(graph),'edges':graph.number_of_edges()}
    if case=='source_diff':
        import packaging.version as a, pip._vendor.packaging.version as b
        x=pathlib.Path(a.__file__).read_text().splitlines();y=pathlib.Path(b.__file__).read_text().splitlines()
        return lambda:difflib.SequenceMatcher(None,x,y,autojunk=False).get_opcodes(),{'lines':[len(x),len(y)]}
    if case=='historical_autocorrelation':
        from statsmodels.datasets import sunspots
        xs=[float(x) for x in sunspots.load_pandas().data['SUNACTIVITY']];mu=sum(xs)/len(xs);xs=[x-mu for x in xs];den=dot(xs,xs)
        return lambda:[dot(xs[:-lag],xs[lag:])/den for lag in range(1,121)],{'observations':len(xs),'lags':120,'dataset':'sunspots 1700–2008'}
    if case=='clinical_gradient':
        from sklearn.datasets import load_diabetes
        data=load_diabetes();rows=data.data.tolist();ys=data.target.tolist();cols=list(map(list,zip(*rows)));n=len(ys)
        def work():
            w=[0.0]*len(cols)
            for _ in range(12):
                err=[dot(row,w)-y for row,y in zip(rows,ys)]
                w=[wi-0.5*dot(col,err)/n for wi,col in zip(w,cols)]
            return w
        return work,{'observations':n,'features':len(cols),'iterations':12,'dataset':'sklearn diabetes regression'}
    if case=='literary_flow':
        import networkx as nx
        g=nx.les_miserables_graph();pairs=[('Valjean','Javert'),('Valjean','Marius'),('Cosette','Thenardier'),('Gavroche','Enjolras')]
        return lambda:[nx.maximum_flow_value(g,a,b,capacity='weight') for a,b in pairs],{'nodes':len(g),'edges':g.number_of_edges(),'dataset':'Les Miserables character co-occurrence'}
    if case=='economic_regression':
        from statsmodels.datasets import macrodata
        df=macrodata.load_pandas().data;x=df['realgdp'].tolist();ys=[df[k].tolist() for k in ('realcons','realinv','realgovt','unemp','cpi','pop','realint')]
        return lambda:[(statistics.linear_regression(x,y),statistics.correlation(x,y)) for y in ys],{'observations':len(x),'variables':len(ys),'dataset':'US macroeconomic data 1959–2009'}
    raise ValueError(case)

def digest(out):return hashlib.sha256(repr(out).encode()).hexdigest()
def worker(case,mode):
    start=time.perf_counter_ns();rt=None;version=None
    if mode!='stock':
        import epona
        version=md.version('epona');assert epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE
        rt=epona.install(enable_zig_jit=False,enable_decimal_json=mode=='experimental',enable_scalar_evolution=mode=='experimental',enable_prepared_sequences=mode=='experimental')
    fn,fixture=prepare(case);setup_ms=(time.perf_counter_ns()-start)/1e6
    t=time.perf_counter_ns();out=fn();first_ms=(time.perf_counter_ns()-t)/1e6;expected=digest(out)
    for _ in range(3):assert digest(fn())==expected
    before=rt.stats() if rt else {};n=CASES[case];t=time.perf_counter_ns();cpu=time.process_time_ns()
    for _ in range(n):out=fn()
    ms=(time.perf_counter_ns()-t)/1e6/n;cpu_ms=(time.process_time_ns()-cpu)/1e6/n;after=rt.stats() if rt else {};assert digest(out)==expected
    hits={t:after.get(t,{}).get(k,0)-before.get(t,{}).get(k,0) for t,k in [('tier1','hits'),('tier2','hits'),('tier3','native_hits')]}
    p=cProfile.Profile();p.enable();out=fn();p.disable();assert digest(out)==expected;s=pstats.Stats(p)
    result=dict(case=case,mode=mode,version=version,fixture=fixture,ms=ms,cpu_ms=cpu_ms,first_ms=first_ms,setup_ms=setup_ms,digest=expected,hits=hits,telemetry=after,calls=s.total_calls,profile_ms=s.total_tt*1000,top=[(str(k),v[1],v[2],v[3]) for k,v in sorted(s.stats.items(),key=lambda kv:kv[1][2],reverse=True)[:10]])
    if rt:rt.uninstall()
    print(json.dumps(result))
if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='worker':worker(*sys.argv[2:]);sys.exit()
    if hasattr(os,'sched_setaffinity'):os.sched_setaffinity(0,{min(os.sched_getaffinity(0))})
    env=os.environ.copy();env.update(PYTHONHASHSEED='0',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1');rows=[];rng=random.Random(2718)
    output=pathlib.Path(__file__).with_name('epona-abstract-real-results.json')
    for case in sys.argv[1:] or CASES:
        for r in range(3):
            modes=['stock','default','experimental'];rng.shuffle(modes)
            for mode in modes:
                p=subprocess.run([sys.executable,__file__,'worker',case,mode],capture_output=True,text=True,env=env,timeout=120)
                row=json.loads(p.stdout.splitlines()[-1]) if p.returncode==0 else dict(case=case,mode=mode,error=p.stderr[-2500:]);row['round']=r;rows.append(row)
                print(case,mode,round(row.get('ms',0),3),row.get('hits',row.get('error')),flush=True)
                output.write_text(json.dumps(rows,indent=2))
