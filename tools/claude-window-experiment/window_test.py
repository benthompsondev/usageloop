"""One bounded Claude window test. Free reads before and after the natural reset,
then one minimal message only if no window has opened by itself."""
import json,os,subprocess,sys,time,datetime as dt
exe=os.path.expanduser("~/.local/bin/claude"+(".exe" if os.name=="nt" else "")); here=os.path.dirname(os.path.abspath(__file__)); os.makedirs(os.path.join(here,"empty"),exist_ok=True)
env={k:v for k,v in os.environ.items() if not k.startswith(("CLAUDE","ANTHROPIC"))}
BASE=["--output-format","stream-json","--verbose","--safe-mode","--no-session-persistence","--tools","","--strict-mcp-config"]
log=open(os.path.join(here,"anchor.jsonl"),"a",encoding="utf-8",buffering=1)
def rec(kind,**k): k={"at":dt.datetime.now().isoformat(timespec="seconds"),"t":round(time.time(),1),"kind":kind,**k}; log.write(json.dumps(k)+"\n"); print(json.dumps(k),flush=True)
def call(prompt,*extra):
    p=subprocess.run([exe,"-p",prompt,*BASE,*extra],capture_output=True,text=True,encoding="utf-8",env=env,stdin=subprocess.DEVNULL,timeout=120,cwd=os.path.join(here,"empty"),creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    out=[]
    for l in p.stdout.splitlines():
        try: out.append(json.loads(l))
        except ValueError: pass
    return p.returncode,out
def read(tag):
    code,ms=call("/usage"); rep=next((m.get("usage_report") for m in ms if m.get("usage_report")),None); res=next((m for m in ms if m.get("type")=="result"),{})
    rl=(rep or {}).get("rate_limits") or {}
    rows=[{k:r.get(k) for k in("kind","group","percent","resets_at","is_active")} for r in rl.get("limits") or []]
    rec("read",tag=tag,exit=code,turns=res.get("num_turns"),cost=res.get("total_cost_usd"),rows=rows,extra=(rl.get("extra_usage") or {}).get("is_enabled"),text=[x for x in (res.get("result") or "").splitlines() if x.startswith("Current")])
    return next((r for r in rows if r["kind"]=="session"),None)
def send():
    code,ms=call("Reply with OK.","--model","haiku","--effort","low","--system-prompt","Reply with OK.")
    res=next((m for m in ms if m.get("type")=="result"),{}); rl=[m["rate_limit_info"] for m in ms if m.get("type")=="rate_limit_event"]
    rec("send",exit=code,error=res.get("is_error"),turns=res.get("num_turns"),cost=res.get("total_cost_usd"),result=(res.get("result") or "")[:60],models=list((res.get("modelUsage") or {})),usage={k:(res.get("usage") or {}).get(k) for k in("input_tokens","cache_creation_input_tokens","output_tokens")},limits=rl)
def active(row): 
    if not row or not row.get("resets_at"): return False
    return dt.datetime.fromisoformat(row["resets_at"].replace("Z","+00:00")).timestamp()>time.time()+1
if __name__=="__main__":
    if sys.argv[1]=="read": read("now"); sys.exit()
    for cycle in range(int(sys.argv[2])):
        row=read("baseline"); 
        if not active(row): rec("note",text="no active window at baseline")
        else:
            reset=dt.datetime.fromisoformat(row["resets_at"].replace("Z","+00:00")).timestamp()
            time.sleep(max(0,reset-90-time.time())); read("90s before reset"); time.sleep(max(0,reset+20-time.time()))
        opened=False
        for tag in ("20s after reset","2m after reset","5m after reset"):
            if active(read(tag)): opened=True; rec("note",text="a window opened without this script"); break
            time.sleep(100 if tag.startswith("20") else 180 if tag.startswith("2m") else 0)
        if not opened:
            sent=time.time(); send(); time.sleep(4); r=read("just after send")
            if active(r): rec("verdict",hours_to_reset=round((dt.datetime.fromisoformat(r["resets_at"].replace("Z","+00:00")).timestamp()-sent)/3600,3))
            time.sleep(60); read("1m after send"); time.sleep(600); read("11m after send")
        time.sleep(30)
