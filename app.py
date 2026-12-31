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
import compose as cp
import claude_import as ci
from PIL import Image

ROOT=Path(__file__).resolve().parent
# Same tested v2 engine plus the v3 extraction/preview hotfix; no Colab dependency invoked.
exec(compile((ROOT/"engine_hotfix.py").read_text(),"engine_hotfix.py","exec"),e.__dict__)
DATA=Path(os.environ.get("DATA_DIR","./data")).resolve()
DATA.mkdir(parents=True,exist_ok=True)
SCOPE_START=161
BRAVE=os.environ.get("BRAVE_SEARCH_API_KEY","")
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

def persist_job():
    e.atomic_json(DATA/"job.json",JOB)

def recovered_job(path):
    """A prior running flag is never treated as a live worker after restart."""
    try:
        recovered=json.loads((path/"job.json").read_text())
        if not isinstance(recovered,dict):return {}
        recovered={k:recovered[k] for k in JOB if k in recovered}
        if recovered.get("running"):
            recovered.update(running=False,stage="interrupted",message="Server đã khởi động lại. Bấm Tiếp tục; logo đã lưu sẽ được bỏ qua.")
        return recovered
    except (OSError,ValueError,TypeError):return {}

JOB.update(recovered_job(DATA))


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
        persist_job()

def ensure_idle():
    if JOB["running"]:raise HTTPException(409,"Đang chạy một phiên; dừng hoặc chờ hoàn tất")

def start_job(fn,kind):
    with LOCK:
        ensure_idle();STOP.clear()
        JOB.update(running=True,stage=kind,done=0,total=0,message="Bắt đầu…",error="",logs=[])
        persist_job()
    def target():
        try:
            fn()
            log("Đã dừng tại điểm an toàn." if STOP.is_set() else "Đã hoàn thành phiên.", "stopped" if STOP.is_set() else "done")
        except Exception as exc:
            # Do not expose raw auth/server secrets from exception text.
            JOB["error"]=str(exc)[:280] if isinstance(exc,RuntimeError) else type(exc).__name__
            log("Phiên kết thúc có lỗi. Kiểm tra trạng thái từng dòng.","error")
        finally:
            with LOCK:
                JOB["running"]=False;persist_job()
    threading.Thread(target=target,daemon=True,name="logoflow-worker").start()

def eligible(r):return True # Canva REST writes are not used in v2.

def logo_complete(r):
    if not r.get("logo_file") or not e.background_ready(r):return False
    try:e.validate_logo(DATA,r);return True
    except Exception:return False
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
    counts={"total":len(rs),"website":sum(bool(r.get("website")) for r in rs),"logos":sum(bool(r.get("logo_file")) and e.background_ready(r) for r in rs),"approved":sum(bool(r.get("approved")) for r in rs),"created":len(cp.cards_meta(DATA)),"review":sum(r.get("status") in ("REVIEW_LOGO","REVIEW_BACKGROUND","REVIEW_WEBSITE","SEARCH_ERROR","REVIEW_NO_GROUNDING") for r in rs)}
    with LOCK:j=dict(JOB);j["logs"]=list(JOB["logs"])
    return {"cards":cp.cards_meta(DATA),"brave":bool(BRAVE),"scope":{"start":SCOPE_START,"end":max((r["stt"] for r in rs),default=None),"input_total":len(full)},"rows":[row_public(r) for r in rs],"counts":counts,"job":j,"gemini":bool(os.environ.get("GEMINI_API_KEY")),"model":MODEL,"persistent":PERSISTENT,"callback":BASE+"/oauth/canva/callback" if BASE else ""}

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
            elif current:
                byid={r["stt"]:r for r in incoming}
                for r in scoped(current):
                    extra=byid[r["stt"]]
                    if not r.get("website") and extra.get("website"):
                        r.update(website=extra["website"],search_done=True,status="WEBSITE_CANDIDATE",manual_override=True)
                e.save(DATA,current)
            return {"total":len(scoped(incoming)),"input_total":len(incoming),"start":SCOPE_START,"end":max(r["stt"] for r in scoped(incoming)),"resumed":bool(current)}
        except HTTPException:raise
        except Exception as exc:raise HTTPException(400,"Không đọc được Excel. Cần cột STT, Tên công ty, Tên viết tắt.")
        finally:tmp.unlink(missing_ok=True)

@app.post("/api/claude",dependencies=[Depends(write_guard)])
def import_claude(file:UploadFile=File(...)):
    with LOCK:
        ensure_idle()
        raw=file.file.read(ci.MAX_ZIP+1)
        if len(raw)>ci.MAX_ZIP:raise HTTPException(413,"File quá lớn")
        try:return ci.import_source(DATA,rows_read(),raw,e,str(file.filename).lower().endswith(".zip"))
        except Exception as exc:raise HTTPException(400,str(exc)[:260])

def local_or_web(row,work,width,height,ai):
    if row.get("import_file"):
        try:
            im=cp.open_image(file_guard(row["import_file"],"incoming"))
            out,bg=e.normalize(im,width,height,ai_fallback=ai)
            return e._v3_save_logo(dict(row),work,im,out,bg,row.get("logo_url") or row.get("website") or "CLAUDE_ZIP","CLAUDE_FILE")
        except Exception as exc:
            return dict(row,status="REVIEW_LOGO",approved=False,error="File import: "+type(exc).__name__)
    return e.one_logo(row,work,width,height,ai)

def brave_website(row):
    res=requests.get("https://api.search.brave.com/res/v1/web/search",headers={"X-Subscription-Token":BRAVE,"Accept":"application/json"},params={"q":row["company"]+" "+row["short_name"]+" trang web chính thức","count":5,"search_lang":"vi","country":"ALL","text_decorations":"false"},timeout=25)
    res.raise_for_status()
    blocked=("facebook.com","linkedin.com","youtube.com","masothue.com","tracuunnt.gdt.gov.vn","yellowpages.vn","wikipedia.org","instagram.com","tiktok.com","topcv.vn","vietnambiz.vn")
    for v in res.json().get("web",{}).get("results",[]):
        url=v.get("url","");p=urlparse(url);h=p.hostname or ""
        if p.scheme!="https" or not h or any(h==d or h.endswith("."+d) for d in blocked):continue
        try:e.validate_public_https(url)
        except Exception:continue
        return {"website":url,"website_evidence":url,"status":"REVIEW_NO_GROUNDING","error":"","search_note":"Brave candidate; verify identity before approval"}
    return {"status":"REVIEW_WEBSITE","error":"Không có website ứng viên rõ ràng"}

class Run(BaseModel):
    start:Optional[int]=None;end:Optional[int]=None;confirm:bool=False;ai:bool=True;workers:int=2
    retry_missing:bool=False
    search_mode:str="existing"

@app.post("/api/run",dependencies=[Depends(write_guard)])
def run(body:Run):
    rs=rows_read()
    if not 1<=body.workers<=4:raise HTTPException(400,"Chọn số luồng hợp lệ")
    body.start,body.end=scope_bounds(rs,body.start,body.end)
    chosen=e.select(scoped(rs),body.start,body.end)
    if not chosen:raise HTTPException(400,"Không có STT trong phạm vi")
    if body.search_mode not in ("existing","brave","gemini"):raise HTTPException(400,"Chọn nguồn tìm website")
    if body.search_mode!="existing" and len(chosen)>10 and not body.confirm:raise HTTPException(400,"Xác nhận chi phí tìm kiếm cho lô lớn")
    if body.search_mode=="brave" and not BRAVE:raise HTTPException(400,"Thiếu BRAVE_SEARCH_API_KEY")
    if body.search_mode=="gemini" and not os.environ.get("GEMINI_API_KEY"):raise HTTPException(400,"Thiếu GEMINI_API_KEY")
    def worker():
        # restore known single test sample; never invent missing logos.
        data=rows_read()
        for i,r in enumerate(data):
            if body.start<=r["stt"]<=body.end and eligible(r) and not r.get("logo_file"):
                pass # Scope starts at 161; no sample logo.
        pending=[r for r in e.select(data,body.start,body.end) if eligible(r) and not r.get("search_done")]
        log(f"Tìm website: {len(pending)} công ty mới; dùng lại checkpoint.","search",0,len(pending))
        if pending and body.search_mode=="brave":
            for i,r in enumerate(pending,1):
                if STOP.is_set():return
                try:
                    result=brave_website(r)
                    r.update(result,search_done=True)
                    e.save(DATA,data)
                except Exception:
                    r.update(status="SEARCH_ERROR",error="Search API lỗi; dừng để tránh gọi lặp");e.save(DATA,data)
                    raise RuntimeError("Brave Search lỗi. Kiểm tra key / quota.")
                log(f"Tìm website {i}/{len(pending)} · STT {r['stt']}","search",i,len(pending))
        elif pending and body.search_mode=="gemini":
            from google import genai
            client=genai.Client(api_key=os.environ["GEMINI_API_KEY"])
            for i in range(0,len(pending),10):
                if STOP.is_set():return
                b=pending[i:i+10];e.run_search(DATA,data,client,MODEL,b[0]["stt"],b[-1]["stt"],10,False)
                if any(r.get("status")=="SEARCH_ERROR" for r in b):raise RuntimeError("Gemini gặp lỗi; không tự gọi lại.")
                log(f"Đã tìm website {min(i+len(b),len(pending))}/{len(pending)}","search",min(i+len(b),len(pending)),len(pending))
        elif pending:
            for r in pending:
                if not (r.get("website") or r.get("logo_url") or r.get("import_file")):r.update(status="REVIEW_WEBSITE",error="Thiếu nguồn; nạp ZIP/CSV Claude")
            e.save(DATA,data)
        targets=[r for r in e.select(data,body.start,body.end) if eligible(r) and (r.get("website") or r.get("logo_url") or r.get("import_file")) and not r.get("approved") and not logo_complete(r) and (body.retry_missing or r.get("status") not in ("REVIEW_LOGO","REVIEW_BACKGROUND"))]
        log(f"Còn {len(targets)} logo có nguồn cần xử lý; bỏ qua logo hợp lệ đã lưu.","logos",0,len(targets))
        # Processing groups of <= workers, stop between waves. The engine skips verified existing files.
        completed=0
        for i in range(0,len(targets),body.workers):
            if STOP.is_set():return
            b=targets[i:i+body.workers]
            # Avoid touching other rows between sparse STTs.
            from concurrent.futures import ThreadPoolExecutor,as_completed
            indexes={r["stt"]:n for n,r in enumerate(data)}
            with ThreadPoolExecutor(max_workers=body.workers) as pool:
                jobs={pool.submit(local_or_web,r,DATA,750,300,body.ai):r for r in b}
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
        before=sum(bool(r.get("approved")) for r in rs)
        skipped=[]
        if body.approved:
            wanted=set(body.ids)
            acceptable=set()
            for r in rs:
                if r["stt"] not in wanted or r.get("approved"):continue
                if r.get("status")=="REVIEW_LOGO" or not logo_complete(r):
                    skipped.append(r["stt"]);continue
                acceptable.add(r["stt"])
            e.approve(DATA,rs,acceptable)
        else:
            for r in rs:
                if r["stt"] in body.ids and eligible(r):
                    r.update(approved=False,status="LOGO_REVIEW")
            e.save(DATA,rs)
        after=sum(bool(r.get("approved")) for r in rs)
        return {"approved":after,"changed":abs(after-before),"skipped":skipped}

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
            next(r for r in rs if r["stt"]==body.stt).pop("import_file",None)
            e.override(rs,{body.stt:{k:v for k,v in {"website":body.website,"logo_url":body.logo_url}.items() if v}})
        except Exception as exc:raise HTTPException(400,"Nguồn phải là URL HTTPS công khai; không sửa logo đã lên Canva")
        e.save(DATA,rs)
    return {"ok":True}

@app.post("/api/cards",dependencies=[Depends(write_guard)])
def upload_cards(file:UploadFile=File(...),mode:str="page"):
    with LOCK:
        ensure_idle();rs=scoped(rows_read())
        if not rs:raise HTTPException(400,"Nạp Excel trước")
        try:
            file.file.seek(0,2)
            if file.file.tell()>cp.MAX_UPLOAD:raise ValueError("ZIP quá lớn; tối đa 160 MB")
            file.file.seek(0)
            meta=cp.import_cards(DATA,file.file,rs,mode)
            return {"cards":meta}
        except Exception as exc:raise HTTPException(400,str(exc)[:220])
@app.get("/api/cards/{stt}",dependencies=[Depends(admin)])
def card_image(stt:int):
    if stt<SCOPE_START or not any(x["stt"]==stt for x in cp.cards_meta(DATA)):raise HTTPException(404)
    return FileResponse(DATA/"cards"/f"{stt}.png",media_type="image/png")

class Layout(BaseModel):
    x:float;y:float;w:float;h:float

@app.post("/api/compose",dependencies=[Depends(write_guard)])
def compose_cards(body:Layout):
    with LOCK:
        ensure_idle();rs=scoped(rows_read());meta=cp.cards_meta(DATA)
        if not meta:raise HTTPException(400,"Nạp ZIP thiệp trước")
        box=(body.x,body.y,body.w,body.h)
        if not (all(__import__("math").isfinite(n) for n in box) and body.x>=0 and body.y>=0 and body.w>0 and body.h>0 and body.x+body.w<=1.000001 and body.y+body.h<=1.000001):raise HTTPException(400,"Chọn vùng logo hợp lệ")
        byid={r["stt"]:r for r in rs};pending=[m for m in meta if byid.get(m["stt"],{}).get("approved") and e.background_ready(byid[m["stt"]])]
        if not pending:raise HTTPException(400,"Chưa có thiệp nào có logo được duyệt")
        tmp=tempfile.SpooledTemporaryFile(max_size=8*1024*1024);report=io.StringIO();wr=__import__("csv").writer(report);wr.writerow(["STT","source","result"])
        try:
            with zipfile.ZipFile(tmp,"w",zipfile.ZIP_STORED) as z:
                for m in meta:
                    stt=m["stt"];r=byid.get(stt,{})
                    if not r.get("approved") or not e.background_ready(r):
                        wr.writerow([stt,m["source"],"SKIP_NOT_APPROVED"]);continue
                    logo=e.validate_logo(DATA,r)
                    im=cp.overlay(cp.open_image(DATA/"cards"/f"{stt}.png"),cp.open_image(logo),box)
                    with tempfile.TemporaryFile() as f:
                        im.save(f,format="PNG");f.seek(0)
                        with z.open(f"{stt:03d}.png","w") as zout:shutil.copyfileobj(f,zout)
                    wr.writerow([stt,m["source"],"CREATED"])
                z.writestr("mapping.csv",report.getvalue().encode("utf-8-sig"))
            tmp.seek(0)
        except Exception:tmp.close();raise HTTPException(400,"Không thể xuất; kiểm tra ảnh và checksum logo")
    def stream():
        try:
            while chunk:=tmp.read(65536):yield chunk
        finally:tmp.close()
    return StreamingResponse(stream(),media_type="application/zip",headers={"Content-Disposition":'attachment; filename="thiep-161-END.zip"'})

@app.get("/api/download/canva-pack",dependencies=[Depends(admin)])
def canva_pack():
    with LOCK:
        ensure_idle()
        rs=sorted(scoped(rows_read()),key=lambda r:r["stt"])
        items=[]
        for i,r in enumerate(rs):
            item={"stt":r["stt"],"page":i+1,"name":r["short_name"]}
            if r.get("approved") and e.background_ready(r):
                im=cp.open_image(e.validate_logo(DATA,r))
                bbox=im.getchannel("A").getbbox()
                if bbox:
                    im=im.crop(bbox);out=io.BytesIO();im.save(out,format="PNG")
                    item.update(width=im.width,height=im.height,data="data:image/png;base64,"+base64.b64encode(out.getvalue()).decode("ascii"))
            items.append(item)
        if not any(x.get("data") for x in items):raise HTTPException(400,"Chưa có logo duyệt")
        raw=json.dumps({"version":1,"start":161,"page_count":len(items),"items":items},ensure_ascii=False).encode()
    return StreamingResponse(iter([raw]),media_type="application/json",headers={"Content-Disposition":'attachment; filename="LogoFlow-Canva-161-END.json"'})

@app.get("/api/download/bulk-xlsx",dependencies=[Depends(admin)])
def bulk_export():
    with LOCK:
        ensure_idle()
        try:out=cp.bulk_xlsx(DATA,[r for r in scoped(rows_read()) if e.background_ready(r)],e.validate_logo)
        except Exception as exc:raise HTTPException(400,"Chưa có logo hợp lệ được duyệt")
    return StreamingResponse(out,media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",headers={"Content-Disposition":'attachment; filename="Canva-Bulk-161-END.xlsx"'})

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
        rs=rows_read()
        if not rs:raise HTTPException(404)
        tmp=tempfile.SpooledTemporaryFile(max_size=8*1024*1024)
        try:
            with zipfile.ZipFile(tmp,"w",zipfile.ZIP_DEFLATED) as z:
                z.write(DATA/"companies.xlsx","companies.xlsx")
                z.writestr("state.json",json.dumps(rs,ensure_ascii=False))
                j=dict(JOB)
                if j.get("running"):j.update(running=False,stage="interrupted",message="Đã khôi phục checkpoint; bấm Tiếp tục để xử lý phần còn lại.")
                z.writestr("job.json",json.dumps(j,ensure_ascii=False))
                seen=set()
                for r in rs:
                    for k,folder in (("logo_file","logos"),("original_file","originals"),("import_file","incoming")):
                        if not r.get(k):continue
                        path=file_guard(r[k],folder)
                        rel=str(path.relative_to(DATA))
                        if rel in seen:continue
                        raw=path.read_bytes()
                        if k=="logo_file" and hashlib.sha256(raw).hexdigest()!=r.get("logo_sha256"):
                            raise ValueError("Logo đang cập nhật")
                        z.writestr(rel,raw);seen.add(rel)
            tmp.seek(0)
        except Exception:
            tmp.close();raise HTTPException(409,"Checkpoint đang cập nhật, thử lại sau")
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
                        if n in names or not (n in ("state.json","companies.xlsx","manifest.csv","review.html","job.json") or re.fullmatch(r"(logos|originals)/group_[0-9]+/[0-9]+\.png|incoming/[0-9]+\.png",n)):raise ValueError()
                        names.add(n);dest=t/n;dest.parent.mkdir(parents=True,exist_ok=True)
                        with z.open(m) as src,dest.open("wb") as out:shutil.copyfileobj(src,out)
                safe_xlsx((t/"companies.xlsx").read_bytes())
                rs=json.loads((t/"state.json").read_text());expected=e.excel_rows(t/"companies.xlsx")
                signature=lambda x:[(r["stt"],r["company"],r["short_name"]) for r in x]
                if signature(rs)!=signature(expected) or not scoped(rs):raise ValueError()
                for r in rs:
                    for k,folder in (("logo_file","logos"),("original_file","originals"),("import_file","incoming")):
                        if r.get(k):
                            p=(t/r[k]).resolve()
                            if not p.is_relative_to((t/folder).resolve()) or not p.is_file():raise ValueError()
                    if r.get("logo_file"):e.validate_logo(t,r)
                for n in ("companies.xlsx","logos","originals","incoming"):
                    if (t/n).exists():shutil.move(str(t/n),str(DATA/n))
                e.save(DATA,rs)
                if (t/"job.json").is_file():
                    old=recovered_job(t);JOB.update(old);JOB.update(running=False,stage="interrupted",message="Đã khôi phục checkpoint; bấm Tiếp tục.");persist_job()
            except Exception:raise HTTPException(400,"Checkpoint không hợp lệ hoặc hash logo sai")
    return {"ok":True}
