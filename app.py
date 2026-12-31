"""Private single-admin dashboard. One process / one queue, server-side APIs."""
import os, time, io, json, secrets, hashlib, base64, threading, shutil, zipfile, tempfile, re
from pathlib import Path
from urllib.parse import urlencode,urlparse
from typing import Optional
import requests
from fastapi import FastAPI, Depends, Request, HTTPException, UploadFile, File
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel
import engine as e

ROOT=Path(__file__).resolve().parent
# Same tested v2 engine plus the v3 extraction/preview hotfix; no Colab dependency invoked.
exec(compile((ROOT/"engine_hotfix.py").read_text(),"engine_hotfix.py","exec"),e.__dict__)
DATA=Path(os.environ.get("DATA_DIR","./data")).resolve()
DATA.mkdir(parents=True,exist_ok=True)
SCOPE_START=161
MODEL=os.environ.get("GEMINI_MODEL","gemini-3.8-flash")
PASSWORD=os.environ.get("ADMIN_PASSWORD","")
USER=os.environ.get("ADMIN_USERNAME","admin")
BASE=os.environ.get("PUBLIC_BASE_URL","").rstrip("/")
ID=os.environ.get("CANVA_CLIENT_ID","")
SECRET=os.environ.get("CANVA_CLIENT_SECRET","")
SCOPE="asset:read asset:write design:content:read design:content:write"
PERSISTENT=os.environ.get("PERSISTENT_STORAGE","false").lower()=="true"
ALLOW_DEV=os.environ.get("ALLOW_LOCAL_DEV","false").lower()=="true"
if not PASSWORD and not ALLOW_DEV:raise RuntimeError("Set ADMIN_PASSWORD (do not expose an unauthenticated dashboard)")
if PASSWORD and len(PASSWORD)<12:raise RuntimeError("ADMIN_PASSWORD must contain at least 12 characters")
if BASE and not (BASE.startswith("https://") or (ALLOW_DEV and BASE.startswith("http://127.0.0.1:"))):
    raise RuntimeError("PUBLIC_BASE_URL must be HTTPS in deployment")
app=FastAPI(title="LogoFlow",docs_url=None,redoc_url=None,openapi_url=None)
basic=HTTPBasic(auto_error=False)
LOCK=threading.RLock(); STOP=threading.Event(); TOKEN_LOCK=threading.RLock()
JOB={"running":False,"stage":"idle","done":0,"total":0,"message":"Sẵn sàng","error":"","logs":[]}
TOK={}; OAUTH={}

def admin(c:Optional[HTTPBasicCredentials]=Depends(basic)):
    if ALLOW_DEV and not PASSWORD:return True
    if not c or not secrets.compare_digest(c.username.encode(),USER.encode()) or not secrets.compare_digest(c.password.encode(),PASSWORD.encode()):
        raise HTTPException(401,"Đăng nhập quản trị",headers={"WWW-Authenticate":'Basic realm="LogoFlow", charset="UTF-8"'})
    return True

def write_guard(request:Request,_=Depends(admin)):
    if request.headers.get("X-Dashboard")!="1":raise HTTPException(403,"Request blocked")
    origin=request.headers.get("origin")
    if origin and BASE and origin.rstrip("/")!=BASE:raise HTTPException(403,"Invalid origin")

@app.middleware("http")
async def secure_headers(request,call_next):
    res=await call_next(request)
    res.headers["Cache-Control"]="no-store"
    res.headers["X-Content-Type-Options"]="nosniff"
    res.headers["Referrer-Policy"]="no-referrer"
    res.headers["X-Frame-Options"]="DENY"
    res.headers["Content-Security-Policy"]="default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    return res

def rows_read():
    p=DATA/"state.json"
    return json.loads(p.read_text()) if p.is_file() else []

def scoped(rows):
    return [r for r in rows if r["stt"]>=SCOPE_START]

def scope_bounds(rows,start=None,end=None):
    available=scoped(rows)
    if not available:raise HTTPException(400,f"Excel không có STT từ {SCOPE_START} trở đi")
    last=max(r["stt"] for r in available)
    start=SCOPE_START if start is None else start
    end=last if end is None else end
    if start<SCOPE_START or end>last or start>end or not e.select(available,start,end):
        raise HTTPException(400,f"Chỉ xử lý STT {SCOPE_START}–{last}")
    return start,end

def log(msg,stage=None,done=None,total=None):
    with LOCK:
        if stage is not None:JOB["stage"]=stage
        if done is not None:JOB["done"]=done
        if total is not None:JOB["total"]=total
        JOB["message"]=str(msg)[:350]
        JOB["logs"]=(JOB["logs"]+[{"time":time.strftime("%H:%M:%S"),"message":str(msg)[:350]}])[-40:]

def ensure_idle():
    if JOB["running"]:raise HTTPException(409,"Đang chạy một phiên; dừng hoặc chờ hoàn tất")

def start_job(fn,kind):
    with LOCK:
        ensure_idle();STOP.clear()
        JOB.update(running=True,stage=kind,done=0,total=0,message="Bắt đầu…",error="",logs=[])
    def target():
        try:
            fn()
            log("Đã dừng tại điểm an toàn." if STOP.is_set() else "Đã hoàn thành phiên.", "stopped" if STOP.is_set() else "done")
        except Exception as exc:
            # Do not expose raw auth/server secrets from exception text.
            JOB["error"]=str(exc)[:280] if isinstance(exc,RuntimeError) else type(exc).__name__
            log("Phiên kết thúc có lỗi. Kiểm tra trạng thái từng dòng.","error")
        finally:
            with LOCK:JOB["running"]=False
    threading.Thread(target=target,daemon=True,name="logoflow-worker").start()

def eligible(r):return not any(r.get(k) for k in ("asset_id","asset_job_id","autofill_job_id","design_id"))
def row_public(r):
    keys=("stt","company","short_name","group","status","website","logo_source","website_evidence","logo_method","background","approved","design_url","error","search_done","asset_id","design_id")
    v={k:r.get(k) for k in keys}
    v["grounded"]=bool(r.get("grounding_sources")) or r.get("logo_method")=="VERIFIED_SAMPLE_CACHE"
    v["has_logo"]=bool(r.get("logo_file") and e.background_ready(r))
    v["has_preview"]=bool(r.get("logo_file"))
    v["has_original"]=bool(r.get("original_file"))
    return v

@app.get("/healthz")
def health():return {"ok":True}
@app.get("/",dependencies=[Depends(admin)])
def home():return FileResponse(ROOT/"static/index.html")
@app.get("/static/{name}",dependencies=[Depends(admin)])
def static(name):
    if name not in ("app.js","style.css"):raise HTTPException(404)
    return FileResponse(ROOT/"static"/name)
@app.get("/api/state",dependencies=[Depends(admin)])
def state():
    full=rows_read();rs=scoped(full)
    counts={"total":len(rs),"website":sum(bool(r.get("website")) for r in rs),"logos":sum(bool(r.get("logo_file")) and e.background_ready(r) for r in rs),"approved":sum(bool(r.get("approved")) for r in rs),"created":sum(bool(r.get("design_id")) for r in rs),"review":sum(r.get("status") in ("REVIEW_LOGO","REVIEW_BACKGROUND","REVIEW_WEBSITE","SEARCH_ERROR","REVIEW_NO_GROUNDING") for r in rs)}
    with LOCK:j=dict(JOB);j["logs"]=list(JOB["logs"])
    return {"scope":{"start":SCOPE_START,"end":max((r["stt"] for r in rs),default=None),"input_total":len(full)},"rows":[row_public(r) for r in rs],"counts":counts,"job":j,"gemini":bool(os.environ.get("GEMINI_API_KEY")),"model":MODEL,"canva_configured":bool(ID and SECRET and BASE),"canva_connected":bool(TOK.get("access_token")) and (time.time()<TOK.get("expires",0) or bool(TOK.get("refresh_token"))),"persistent":PERSISTENT,"callback":BASE+"/oauth/canva/callback" if BASE else ""}

def file_guard(path,kind):
    root=(DATA/kind).resolve()
    p=(DATA/path).resolve()
    if not p.is_relative_to(root) or not p.is_file():raise HTTPException(404)
    return p

@app.get("/api/logo/{stt}/{kind}",dependencies=[Depends(admin)])
def logo(stt:int,kind:str):
    if stt<SCOPE_START or kind not in ("original","processed"):raise HTTPException(404)
    row=next((r for r in rows_read() if r["stt"]==stt),None)
    if not row:raise HTTPException(404)
    k="original_file" if kind=="original" else "logo_file"
    if not row.get(k):raise HTTPException(404)
    return FileResponse(file_guard(row[k],"originals" if kind=="original" else "logos"),media_type="image/png")

def safe_xlsx(raw):
    if len(raw)>8*1024*1024:raise HTTPException(413,"Excel quá lớn")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            if len(z.infolist())>2000 or sum(i.file_size for i in z.infolist())>50*1024*1024:raise ValueError()
    except Exception:raise HTTPException(400,"Excel .xlsx không hợp lệ")
@app.post("/api/upload",dependencies=[Depends(write_guard)])
def upload(file:UploadFile=File(...)):
    raw=file.file.read(8*1024*1024+1);safe_xlsx(raw)
    with LOCK:
        ensure_idle()
        tmp=DATA/"upload.tmp.xlsx";tmp.write_bytes(raw)
        try:
            incoming=e.excel_rows(tmp)
            if len(incoming)>2000:raise ValueError("Tối đa 2000 dòng")
            if not scoped(incoming):raise HTTPException(400,f"Excel không có STT từ {SCOPE_START} trở đi")
            current=rows_read()
            signature=lambda rs:[(r["stt"],r["company"],r["short_name"]) for r in rs]
            if current and signature(current)!=signature(incoming):raise HTTPException(409,"Đã có project khác; không ghi đè checkpoint. Tạo instance mới để đổi danh sách.")
            if not current:
                tmp.replace(DATA/"companies.xlsx");e.save(DATA,incoming)
            return {"total":len(scoped(incoming)),"input_total":len(incoming),"start":SCOPE_START,"end":max(r["stt"] for r in scoped(incoming)),"resumed":bool(current)}
        except HTTPException:raise
        except Exception as exc:raise HTTPException(400,"Không đọc được Excel. Cần cột STT, Tên công ty, Tên viết tắt.")
        finally:tmp.unlink(missing_ok=True)

class Run(BaseModel):
    start:Optional[int]=None;end:Optional[int]=None;confirm:bool=False;ai:bool=True;workers:int=2
    retry_missing:bool=False

@app.post("/api/run",dependencies=[Depends(write_guard)])
def run(body:Run):
    rs=rows_read()
    if not 1<=body.workers<=4:raise HTTPException(400,"Chọn số luồng hợp lệ")
    body.start,body.end=scope_bounds(rs,body.start,body.end)
    chosen=e.select(scoped(rs),body.start,body.end)
    if not chosen:raise HTTPException(400,"Không có STT trong phạm vi")
    if len(chosen)>10 and not body.confirm:raise HTTPException(400,"Xác nhận quota Gemini cho lô lớn")
    to_search=[r for r in chosen if eligible(r) and not r.get("search_done")]
    if any(not (r["stt"]==1 and r["short_name"]=="Shinhan Life Vietnam" and "SHINHAN LIFE" in r["company"].upper()) for r in to_search) and not os.environ.get("GEMINI_API_KEY"):raise HTTPException(400,"Thiếu GEMINI_API_KEY trên server")
    def worker():
        # restore known single test sample; never invent missing logos.
        data=rows_read()
        for i,r in enumerate(data):
            if body.start<=r["stt"]<=body.end and eligible(r) and not r.get("logo_file"):
                seed=e._v3_seed_shinhan(dict(r),DATA,750,300)
                if seed:data[i]=seed;e.save(DATA,data)
        pending=[r for r in e.select(data,body.start,body.end) if eligible(r) and not r.get("search_done")]
        log(f"Tìm website: {len(pending)} công ty mới; dùng lại checkpoint.","search",0,len(pending))
        if pending:
            from google import genai
            client=genai.Client(api_key=os.environ["GEMINI_API_KEY"])
            for i in range(0,len(pending),10):
                if STOP.is_set():return
                b=pending[i:i+10];e.run_search(DATA,data,client,MODEL,b[0]["stt"],b[-1]["stt"],10,False)
                if any(r.get("status")=="SEARCH_ERROR" for r in b):raise RuntimeError("Gemini gặp lỗi; không tự gọi lại. Kiểm tra quota/model.")
                log(f"Đã tìm website {min(i+len(b),len(pending))}/{len(pending)}","search",min(i+len(b),len(pending)),len(pending))
        targets=[r for r in e.select(data,body.start,body.end) if eligible(r) and r.get("website") and (not r.get("logo_file") or not e.background_ready(r)) and (body.retry_missing or r.get("status") not in ("REVIEW_LOGO","REVIEW_BACKGROUND"))]
        log(f"Xử lý {len(targets)} logo chưa hoàn tất.","logos",0,len(targets))
        # Processing groups of <= workers, stop between waves. The engine skips verified existing files.
        completed=0
        for i in range(0,len(targets),body.workers):
            if STOP.is_set():return
            b=targets[i:i+body.workers]
            # Avoid touching other rows between sparse STTs.
            from concurrent.futures import ThreadPoolExecutor,as_completed
            indexes={r["stt"]:n for n,r in enumerate(data)}
            with ThreadPoolExecutor(max_workers=body.workers) as pool:
                jobs={pool.submit(e.one_logo,r,DATA,750,300,body.ai):r for r in b}
                for future in as_completed(jobs):
                    r=jobs[future]
                    try:new=future.result()
                    except Exception as exc:new=dict(r,status="REVIEW_LOGO",approved=False,error=type(exc).__name__)
                    data[indexes[r["stt"]]]=new;e.save(DATA,data)
                    completed+=1
                    log(f"{new['stt']:03d} · {new['short_name']} · {new['status']}","logos",completed,len(targets))
        e.save_review(DATA,data)
    start_job(worker,"search");return {"started":True}

@app.post("/api/stop",dependencies=[Depends(write_guard)])
def stop():
    STOP.set();log("Đang dừng sau request/nhóm hiện tại.");return {"stopping":True}

class Approve(BaseModel):
    ids:list[int];approved:bool=True
@app.post("/api/approve",dependencies=[Depends(write_guard)])
def approve(body:Approve):
    with LOCK:
        ensure_idle();rs=rows_read()
        if any(x<SCOPE_START for x in body.ids):raise HTTPException(400,f"Chỉ duyệt STT từ {SCOPE_START}")
        if body.approved:e.approve(DATA,rs,set(body.ids))
        else:
            for r in rs:
                if r["stt"] in body.ids and eligible(r):
                    r.update(approved=False,status="LOGO_REVIEW")
            e.save(DATA,rs)
        return {"approved":sum(bool(r.get("approved")) for r in rs)}

class Override(BaseModel):
    stt:int;website:str="";logo_url:str=""
@app.post("/api/override",dependencies=[Depends(write_guard)])
def override(body:Override):
    with LOCK:
        ensure_idle();rs=rows_read()
        if body.stt<SCOPE_START or not any(r["stt"]==body.stt for r in rs):raise HTTPException(404,"Không tìm thấy công ty trong phạm vi")
        if not (body.website or body.logo_url):raise HTTPException(400,"Nhập website hoặc URL ảnh")
        try:
            for u in (body.website,body.logo_url):
                if u:e.validate_public_https(u)
            e.override(rs,{body.stt:{k:v for k,v in {"website":body.website,"logo_url":body.logo_url}.items() if v}})
        except Exception as exc:raise HTTPException(400,"Nguồn phải là URL HTTPS công khai; không sửa logo đã lên Canva")
        e.save(DATA,rs)
    return {"ok":True}

def oauth_exchange(form):
    r=requests.post("https://api.canva.com/rest/v1/oauth/token",auth=(ID,SECRET),data=form,timeout=30)
    if not r.ok:raise RuntimeError("Canva OAuth HTTP "+str(r.status_code))
    v=r.json()
    if not v.get("access_token"):raise RuntimeError("Canva không trả access token")
    with TOKEN_LOCK:
        TOK.update(access_token=v["access_token"],refresh_token=v.get("refresh_token",TOK.get("refresh_token","")),expires=time.time()+int(v.get("expires_in",14400)))

@app.get("/oauth/canva/start",dependencies=[Depends(admin)])
def oauth_start():
    if not ID or not SECRET or not BASE:raise HTTPException(400,"Thiếu CANVA_CLIENT_ID, CANVA_CLIENT_SECRET hoặc PUBLIC_BASE_URL")
    with LOCK:
        ensure_idle();state=secrets.token_urlsafe(32);verifier=secrets.token_urlsafe(64)
        OAUTH.clear();OAUTH[state]=(verifier,time.time()+600)
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return RedirectResponse("https://www.canva.com/api/oauth/authorize?"+urlencode({"code_challenge":challenge,"code_challenge_method":"s256","scope":SCOPE,"response_type":"code","client_id":ID,"state":state,"redirect_uri":BASE+"/oauth/canva/callback"}))

@app.get("/oauth/canva/callback",dependencies=[Depends(admin)])
def oauth_callback(state:str="",code:str="",error:str=""):
    with LOCK:
        pending=OAUTH.pop(state,None)
    if not pending or pending[1]<time.time() or not code or error:raise HTTPException(400,"OAuth không hợp lệ hoặc hết hạn")
    try:oauth_exchange({"grant_type":"authorization_code","code_verifier":pending[0],"redirect_uri":BASE+"/oauth/canva/callback","code":code})
    except Exception:raise HTTPException(400,"Canva từ chối cấp token. Kiểm tra app/redirect/quyền.")
    return RedirectResponse("/",status_code=303)

def token():
    with TOKEN_LOCK:
        if TOK.get("access_token") and TOK.get("expires",0)>time.time()+90:return TOK["access_token"]
        if TOK.get("refresh_token"):
            oauth_exchange({"grant_type":"refresh_token","refresh_token":TOK["refresh_token"]})
            return TOK["access_token"]
        raise RuntimeError("Chưa kết nối Canva hoặc phiên đã hết hạn")

@app.post("/api/disconnect",dependencies=[Depends(write_guard)])
def disconnect():
    with LOCK:
        ensure_idle()
        with TOKEN_LOCK:TOK.clear()
    return {"ok":True}

class CanvaRun(BaseModel):
    start:Optional[int]=None;end:Optional[int]=None;template:str="";mode:str="create_design";confirm:bool=False
@app.post("/api/canva",dependencies=[Depends(write_guard)])
def canva(body:CanvaRun):
    if not body.confirm:raise HTTPException(400,"Cần xác nhận tạo thiết kế trên Canva")
    body.start,body.end=scope_bounds(rows_read(),body.start,body.end)
    if body.mode not in ("create_design","upload_only"):raise HTTPException(400,"Chế độ không hợp lệ")
    if body.mode=="create_design":
        try:e.canva_id_from_url(body.template)
        except Exception:raise HTTPException(400,"Nhập ID hoặc URL editor mẫu Canva đầy đủ")
    if not TOK.get("access_token"):raise HTTPException(400,"Kết nối Canva trước")
    def worker():
        data=rows_read()
        chosen=[r for r in e.select(data,body.start,body.end) if r.get("approved") and e.background_ready(r) and r.get("logo_file") and (not r.get("design_id") if body.mode=="create_design" else not r.get("asset_id"))]
        log(f"Canva: {len(chosen)} logo đã duyệt","canva",0,len(chosen))
        for i,r in enumerate(chosen,1):
            if STOP.is_set():return
            e.run_canva(DATA,data,token(),r["stt"],r["stt"],body.template,body.mode,True)
            if r.get("error"):raise RuntimeError(f"Canva dừng tại STT {r['stt']}: kiểm tra lỗi dòng; không tự POST lại")
            log(f"STT {r['stt']:03d} · {r['status']}","canva",i,len(chosen))
            if STOP.wait(2.2):return
    start_job(worker,"canva");return {"started":True}

@app.get("/api/download/manifest",dependencies=[Depends(admin)])
def manifest():
    rs=scoped(rows_read())
    if not rs:raise HTTPException(404)
    import csv
    out=io.StringIO()
    writer=csv.DictWriter(out,fieldnames=e.FIELDS,extrasaction="ignore");writer.writeheader()
    for r in rs:
        v=dict(r);v["grounding_sources"]=" | ".join(v.get("grounding_sources",[]))
        writer.writerow({k:("'"+val if isinstance(val,str) and val.startswith(("=","+","-","@")) else val) for k,val in v.items()})
    return StreamingResponse(iter([out.getvalue().encode("utf-8-sig")]),media_type="text/csv",headers={"Content-Disposition":'attachment; filename="manifest-161-end.csv"'})

@app.get("/api/download/checkpoint",dependencies=[Depends(admin)])
def checkpoint():
    with LOCK:
        ensure_idle()
        if not (DATA/"state.json").exists():raise HTTPException(404)
        tmp=tempfile.SpooledTemporaryFile(max_size=8*1024*1024)
        with zipfile.ZipFile(tmp,"w",zipfile.ZIP_DEFLATED) as z:
            for p in [DATA/"companies.xlsx",DATA/"state.json",DATA/"manifest.csv",*[x for folder in ("logos","originals") for x in (DATA/folder).glob("**/*.png")]]:
                if p.is_file():z.write(p,str(p.relative_to(DATA)))
        tmp.seek(0)
    def stream():
        try:
            while chunk:=tmp.read(65536):yield chunk
        finally:tmp.close()
    return StreamingResponse(stream(),media_type="application/zip",headers={"Content-Disposition":'attachment; filename="logoflow-checkpoint.zip"'})

@app.post("/api/import",dependencies=[Depends(write_guard)])
def import_checkpoint(file:UploadFile=File(...)):
    # Import only into a fresh instance. No secrets, safe filenames, validated hashes.
    with LOCK:
        ensure_idle()
        if rows_read():raise HTTPException(409,"Chỉ nhập checkpoint vào project trống")
        raw=file.file.read(100*1024*1024+1)
        if len(raw)>100*1024*1024:raise HTTPException(413,"Checkpoint quá lớn")
        with tempfile.TemporaryDirectory(dir=DATA) as td:
            t=Path(td)
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as z:
                    members=z.infolist()
                    if len(members)>5000 or sum(i.file_size for i in members)>400*1024*1024:raise ValueError()
                    names=set()
                    for m in members:
                        n=m.filename
                        if m.is_dir():continue
                        if n in names or not (n in ("state.json","companies.xlsx","manifest.csv","review.html") or re.fullmatch(r"(logos|originals)/group_[0-9]+/[0-9]+\.png",n)):raise ValueError()
                        names.add(n);dest=t/n;dest.parent.mkdir(parents=True,exist_ok=True)
                        with z.open(m) as src,dest.open("wb") as out:shutil.copyfileobj(src,out)
                safe_xlsx((t/"companies.xlsx").read_bytes())
                rs=json.loads((t/"state.json").read_text());expected=e.excel_rows(t/"companies.xlsx")
                signature=lambda x:[(r["stt"],r["company"],r["short_name"]) for r in x]
                if signature(rs)!=signature(expected) or not scoped(rs):raise ValueError()
                for r in rs:
                    for k,folder in (("logo_file","logos"),("original_file","originals")):
                        if r.get(k):
                            p=(t/r[k]).resolve()
                            if not p.is_relative_to((t/folder).resolve()) or not p.is_file():raise ValueError()
                    if r.get("logo_file"):e.validate_logo(t,r)
                for n in ("companies.xlsx","logos","originals"):
                    if (t/n).exists():shutil.move(str(t/n),str(DATA/n))
                e.save(DATA,rs)
            except Exception:raise HTTPException(400,"Checkpoint không hợp lệ hoặc hash logo sai")
    return {"ok":True}
