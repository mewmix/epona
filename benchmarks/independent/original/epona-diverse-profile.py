import sys, time, json, re, csv, io, struct, gzip, random, sqlite3, hashlib, statistics, subprocess, os, cProfile, pstats
from xml.etree import ElementTree as ET
CASES={'sensor':20,'packets':12,'regex':10,'csv':5,'xml':5,'gzip':5,'msgpack':10,'sqlite':5,'sympy':4,'fft':20,'graph':2,'schema':3,'jinja':5,'json':5}
def sensor(n):
    x=0.0; total=0.0
    for i in range(n):
        x=0.98*x+0.02*(i%127)
        total+=x*x
    return total

def prepare(c):
    if c=='sensor':return lambda:sensor(50000)
    if c=='packets':
        p=struct.Struct('<IhHf');b=b''.join(p.pack(i,i%1000-500,i%256,i/32) for i in range(12000))
        def work():
            total=0.0; alarms=0
            for seq,temp,flags,value in p.iter_unpack(b):
                total+=value;alarms+=bool(flags&1 and temp>0)
            return total,alarms
        return work
    if c=='regex':
        lines=[f'{"ERROR" if i%11==0 else "INFO"} device-{i%128} duration={i%500}ms' for i in range(12000)];pat=re.compile(r'(ERROR|INFO) (device-\d+) duration=(\d+)ms')
        def work():
            d={}
            for line in lines:
                m=pat.search(line)
                if m and m[1]=='ERROR':d[m[2]]=d.get(m[2],0)+int(m[3])
            return sorted(d.items())
        return work
    if c=='csv':
        raw='device,temp,voltage\n'+''.join(f'{i%128},{i%1000/10},{4.5+i%11/10}\n' for i in range(15000))
        return lambda:sum(float(r['temp'])*float(r['voltage']) for r in csv.DictReader(io.StringIO(raw)))
    if c=='xml':
        raw='<inventory>'+''.join(f'<device id="{i}"><name>unit-{i}</name><capacity>{i%16+1}</capacity></device>' for i in range(5000))+'</inventory>'
        return lambda:sum(int(e.text) for e in ET.fromstring(raw).iter('capacity'))
    if c=='gzip':
        data=random.Random(21).randbytes(262144)+b'firmware telemetry\n'*16000
        return lambda:gzip.decompress(gzip.compress(data,mtime=0))
    if c=='msgpack':
        import msgpack
        data=[{'id':i,'value':i/13,'name':f'unit-{i}'} for i in range(5000)]
        return lambda:msgpack.unpackb(msgpack.packb(data,use_bin_type=True),raw=False)
    if c=='sqlite':
        db=sqlite3.connect(':memory:');db.execute('create table t(device int,temp real)');db.executemany('insert into t values(?,?)',[(i%128,i%1000/10) for i in range(30000)])
        return lambda:db.execute('select device,count(*),avg(temp),max(temp) from t group by device order by device').fetchall()
    if c=='sympy':
        import sympy as s
        x,y,z=s.symbols('x y z');expr=(x+2*y-z+1)**8
        return lambda:str(s.expand(expr))
    if c=='fft':
        import numpy as np
        x=np.random.default_rng(21).normal(size=65536)
        return lambda:np.abs(np.fft.rfft(x)).tobytes()
    if c=='graph':
        import networkx as nx
        g=nx.barabasi_albert_graph(600,4,seed=21)
        return lambda:[sorted(nx.triangles(g).items()),sorted(nx.single_source_shortest_path_length(g,0).items())]
    if c=='schema':
        from jsonschema import Draft202012Validator
        v=Draft202012Validator({'type':'array','items':{'type':'object','properties':{'id':{'type':'integer'},'name':{'type':'string'},'value':{'type':'number'}},'required':['id','name','value'],'additionalProperties':False}});data=[{'id':i,'name':f'unit-{i}','value':i/13} for i in range(1200)]
        def work():v.validate(data);return len(data)
        return work
    if c=='jinja':
        from jinja2 import Environment
        t=Environment(autoescape=True).from_string('<table>{% for row in rows %}<tr>{% for cell in row %}<td>{{ cell }}</td>{% endfor %}</tr>{% endfor %}</table>');rows=[[f'unit-{r}&<{k}>' for k in range(10)] for r in range(400)]
        return lambda:t.render(rows=rows)
    if c=='json':
        raw=json.dumps([{'id':i,'x':i/17,'y':i/23,'z':i/31} for i in range(5000)])
        return lambda:json.dumps(json.loads(raw))
def digest(x):return hashlib.sha256(x if isinstance(x,bytes) else repr(x).encode()).hexdigest()
def worker(c,mode):
    rt=None
    if mode!='stock':
        import epona
        rt=epona.install(enable_zig_jit=False,enable_decimal_json=mode=='experimental',enable_scalar_evolution=mode=='experimental',enable_prepared_sequences=mode=='experimental')
    f=prepare(c);expected=digest(f())
    for _ in range(3):assert digest(f())==expected
    before=rt.stats() if rt else {};n=CASES[c];t=time.perf_counter_ns();cpu=time.process_time_ns()
    for _ in range(n):out=f()
    ms=(time.perf_counter_ns()-t)/1e6/n;cpu_ms=(time.process_time_ns()-cpu)/1e6/n;after=rt.stats() if rt else {};assert digest(out)==expected
    hits={t:after.get(t,{}).get(k,0)-before.get(t,{}).get(k,0) for t,k in [('tier1','hits'),('tier2','hits'),('tier3','native_hits')]}
    p=cProfile.Profile();p.enable();out=f();p.disable();assert digest(out)==expected;s=pstats.Stats(p)
    result=dict(case=c,mode=mode,ms=ms,cpu_ms=cpu_ms,digest=expected,hits=hits,telemetry=after,calls=s.total_calls,profile_ms=s.total_tt*1000,top=[(str(k),v[1],v[2],v[3]) for k,v in sorted(s.stats.items(),key=lambda kv:kv[1][2],reverse=True)[:8]])
    if rt:rt.uninstall()
    print(json.dumps(result))
if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='worker':worker(*sys.argv[2:]);sys.exit()
    if hasattr(os,'sched_setaffinity'):os.sched_setaffinity(0,{min(os.sched_getaffinity(0))})
    env=os.environ.copy();env.update(PYTHONHASHSEED='0',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1');rows=[];rng=random.Random(21)
    for c in sys.argv[1:] or CASES:
        for i in range(3):
            modes=['stock','default','experimental'];rng.shuffle(modes)
            for m in modes:
                p=subprocess.run([sys.executable,__file__,'worker',c,m],capture_output=True,text=True,env=env,timeout=60)
                r=json.loads(p.stdout.splitlines()[-1]) if p.returncode==0 else dict(case=c,mode=m,error=p.stderr[-2000:]);r['round']=i;rows.append(r)
                print(c,m,round(r.get('ms',0),3),r.get('hits',r.get('error')),flush=True)
        with open('epona-diverse-results.json','w') as f:json.dump(rows,f,indent=2)
