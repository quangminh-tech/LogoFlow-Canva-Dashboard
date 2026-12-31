# Canva AutoLogo v2 → v3 hotfix. Run inside a notebook AFTER engine cell 2.
# Reuses existing Excel, state and Gemini website search. No LLM/API requests here.
import base64, io, json, re, sys, subprocess, threading, shutil, unicodedata
from urllib.parse import urljoin, urlparse, unquote_to_bytes
from pathlib import Path
from PIL import Image

_V3_BROWSER_LOCK = threading.Lock()
_V3_BROWSER_ERROR = None
_V3_BROWSER_READY = False
_V3_BROWSER_EXEC = None
_V3_SEED = ""
_V3_ORIGINAL = ""
_V3_EXCLUDE = re.compile(r"favicon|apple-touch|social[-_ ]?icon|partner|sponsor|payment|client[-_ ]?logo|footer[-_ ]?logo|banner|slider|carousel|placeholder|captcha", re.I)
_V3_MARKER = re.compile(r"logo|logotype|wordmark|brand(?:[-_ ]?(?:mark|identity|logo))|navbar-brand|site[-_ ]?brand|site[-_ ]?identity",re.I)
_V3_CSS = re.compile(r"url\(\s*['\"]?([^)'\"]+)['\"]?\s*\)", re.I)

def _v3_fold(s):
    return "".join(c for c in unicodedata.normalize("NFKD",str(s).lower()) if not unicodedata.combining(c))

def _v3_brand(desc,short):
    d=_v3_fold(desc)
    key=_v3_fold(short)
    if len(key)>=3 and key in d: return True
    terms=[w for w in re.findall(r"[a-z0-9]+",key) if len(w)>=4 and w not in {"vietnam","finance","group","bank","company","corporation","limited","life"}]
    return bool(terms and any(w in d for w in terms))

def _v3_static_html(raw,final,short):
    """Rank explicit logos in JSON-LD, HTML, lazy/picture, inline SVG/CSS and home links."""
    from bs4 import BeautifulSoup
    soup=BeautifulSoup(raw,"html.parser")
    candidates={}
    def add(v,score,kind="url"):
        if not isinstance(v,str) or not v.strip(): return
        v=v.strip()
        if kind=="url":
            if v.startswith("data:image/"):
                if len(v)>2_800_000: return
                kind="data"
            else:
                v=urljoin(final,v)
                if urlparse(v).scheme!="https" or _V3_EXCLUDE.search(v): return
        if kind=="inline" and (len(v)>2_000_000 or "<svg" not in v.lower()): return
        k=(kind,v)
        candidates[k]=max(score,candidates.get(k,-1))
    def add_srcset(value,score):
        if not value: return
        for part in str(value).split(","):
            url=part.strip().split()
            if url: add(url[0],score)
    def walk(o):
        if isinstance(o,dict):
            val=o.get("logo")
            if isinstance(val,dict): add(val.get("url") or val.get("contentUrl"),125)
            elif isinstance(val,str): add(val,125)
            for x in o.values(): walk(x)
        elif isinstance(o,list):
            for x in o: walk(x)
    for sc in soup.select('script[type="application/ld+json"]'):
        try: walk(json.loads(sc.string or sc.get_text()))
        except (ValueError,TypeError): pass
    for tag in soup.select('img, svg, [style*="url("]'):
        def desc_of(t):
            return " ".join(str(t.get(k,"")) for k in ("alt","aria-label","class","id","src","data-src","title","role","style"))
        own=desc_of(tag)
        near=" ".join(desc_of(t) for t in list(tag.parents)[:3] if getattr(t,"attrs",None))
        desc=own+" "+near
        if _V3_EXCLUDE.search(re.sub(r"placeholder","",desc,flags=re.I)): continue
        anc=tag.find_parent("a")
        header=tag.find_parent(["header","nav"]) or bool(re.search(r"header|navbar|masthead",near,re.I))
        home=False
        if anc:
            href=urljoin(final,anc.get("href") or "")
            hp=urlparse(href);fp=urlparse(final)
            home=bool(anc.get("href")) and hp.hostname==fp.hostname and hp.path.rstrip("/") in ("","/vi","/en","/vn","/home")
        marked=bool(_V3_MARKER.search(desc))
        branded=_v3_brand(own,short)
        if not (marked or (header and (home or branded))): continue
        score=(100 if marked else 70)+(15 if header else 0)+(12 if branded else 0)
        if tag.name=="img":
            for k in ("data-src","data-lazy-src","data-original","data-actualsrc","data-image","src"):
                add(tag.get(k),score+(4 if k!="src" else 0))
            for k in ("srcset","data-srcset"): add_srcset(tag.get(k),score+2)
            pic=tag.find_parent("picture")
            if pic:
                for t in pic.select("source"):
                    add_srcset(t.get("srcset") or t.get("data-srcset"),score+2)
        elif tag.name=="svg":
            if not tag.get("xmlns"): tag["xmlns"]="http://www.w3.org/2000/svg"
            svg=str(tag)
            for attr in ("viewBox","preserveAspectRatio","gradientUnits","gradientTransform","patternUnits","patternTransform","clipPathUnits","maskUnits","maskContentUnits","markerWidth","markerHeight","refX","refY","textLength","lengthAdjust"):
                svg=re.sub(r"(?i)\b"+attr.lower()+r"(?==)",attr,svg)
            for name in ("linearGradient","radialGradient","clipPath","textPath","foreignObject"):
                svg=re.sub(r"(?i)(</?)"+name.lower()+r"(?=[\s>])",lambda m:m.group(1)+name,svg)
            add(svg,score+6,"inline")
        for val in _V3_CSS.findall(str(tag.get("style",""))):
            add(val,score+3)
    for tag in soup.select('link[rel="image_src"],meta[itemprop="logo"]'):
        val=tag.get("href") or tag.get("content")
        if val and (_V3_MARKER.search(val) or tag.get("itemprop")=="logo"): add(val,90)
    return [(kind,v,score) for (kind,v),score in sorted(candidates.items(),key=lambda x:x[1],reverse=True)]

def _v3_decode_candidate(kind,value,website):
    if kind=="url":
        raw,source,ctype=fetch(value)
        return read_image(raw,ctype),source,"WEBSITE_FILE"
    if kind=="inline":
        return read_image(value.encode(),"image/svg+xml"),website,"WEBSITE_INLINE_SVG"
    if kind=="data":
        meta,payload=value.split(",",1)
        raw=base64.b64decode(payload,validate=True) if ";base64" in meta else unquote_to_bytes(payload)
        if len(raw)>2_000_000: raise ValueError("Inline image too large")
        return read_image(raw,meta.split(":")[1].split(";")[0]),website,"WEBSITE_DATA_IMAGE"
    raise ValueError("Unknown candidate")

def _v3_install_browser():
    global _V3_BROWSER_ERROR,_V3_BROWSER_READY,_V3_BROWSER_EXEC
    if _V3_BROWSER_READY:return
    if _V3_BROWSER_ERROR:raise RuntimeError(_V3_BROWSER_ERROR)
    try:
        try: import playwright
        except ImportError:
            print("Cài trình duyệt cloud cho các website động (một lần, không dùng Gemini).",flush=True)
            subprocess.run([sys.executable,"-m","pip","install","-q","playwright"],check=True,timeout=180)
        from playwright.sync_api import sync_playwright
        _V3_BROWSER_EXEC=None
        with sync_playwright() as pw:
            if not Path(pw.chromium.executable_path).is_file():
                print("Tải Chromium trên Colab, có thể mất vài phút.",flush=True)
                subprocess.run([sys.executable,"-m","playwright","install","chromium"],check=True,timeout=300)
        _V3_BROWSER_READY=True
    except Exception as exc:
        _V3_BROWSER_ERROR="Browser setup failed: "+str(exc)[:180];raise RuntimeError(_V3_BROWSER_ERROR) from exc

_V3_SELECT='img,svg,[class*="logo" i],[id*="logo" i],[class*="brand" i],[id*="brand" i],a[aria-label]'
_V3_RANK_JS = """(els,short) => {
  const brand = (s) => {let k=short.toLowerCase().split(/\\W+/).filter(x=>x.length>=4&&!['vietnam','finance','group','bank','life','company','limited'].includes(x));return s.includes(short.toLowerCase())||k.some(x=>s.includes(x))};
  const attrs=e=> [e.id,e.getAttribute('class'),e.getAttribute('alt'),e.getAttribute('aria-label'),e.getAttribute('title'),e.getAttribute('src')].join(' ').toLowerCase();
  return els.map((el,i)=>{
    const rect=el.getBoundingClientRect(),cs=getComputedStyle(el);
    if(rect.width<18||rect.height<10||rect.width>600||rect.height>230||rect.width/rect.height<.55||cs.display==='none'||cs.visibility==='hidden'||cs.opacity==='0')return null;
    const own=attrs(el),near=attrs(el.parentElement||el)+' '+attrs(el.parentElement?.parentElement||el),desc=own+' '+near;
    if(/favicon|social.icon|sponsor|partner|payment|client.logo|footer.logo|banner|slider|carousel|captcha/.test(desc))return null;
    const marked=/logo|logotype|wordmark|navbar.brand|site.brand|site.identity|brand.mark|brand.logo/.test(desc);
    const header=!!el.closest('header,nav,[class*="header" i],[id*="header" i]');
    const a=el.closest('a');let home=false;
    if(a&&a.href){try{const u=new URL(a.href);home=u.origin===location.origin&&['','/','/vi','/en','/vn','/home'].includes(u.pathname.replace(/\\/$/,''))}catch{}}
    const tag=el.tagName.toLowerCase(),img=tag==='img'||tag==='svg',bg=cs.backgroundImage!=='none';
    if(!(marked||(header&&(home||brand(own)))))return null;
    if(!img&&!bg&&!el.querySelector('img,svg')&&!marked)return null;
    if(tag==='img'&&(!el.complete||!el.naturalWidth))return null;
    let score=(marked?100:65)+(header?15:0)+(brand(own)?12:0)+(img?16:0)+(bg?5:0)+(rect.top>=0&&rect.top<300?8:0);
    if(!img&&!bg&&el.querySelector('img,svg'))score-=35;
    return {i,score,src:tag==='img'?(el.currentSrc||el.src||''):'',tag};
  }).filter(Boolean).sort((a,b)=>b.score-a.score)
}"""

def _v3_rank_page(page,short):
    return page.locator(_V3_SELECT).evaluate_all(_V3_RANK_JS,short)[:5]

def _v3_browser_images(website,short):
    """Public website only, fresh browser context; no sign-in or anti-bot bypass."""
    with _V3_BROWSER_LOCK:
        _v3_install_browser()
        from playwright.sync_api import sync_playwright
        validate_public_https(website)
        with sync_playwright() as pw:
            opts={"headless":True}
            if _V3_BROWSER_EXEC:opts["executable_path"]=_V3_BROWSER_EXEC
            browser=pw.chromium.launch(**opts)
            try:
                ctx=browser.new_context(viewport={"width":1440,"height":900},device_scale_factor=2,service_workers="block",accept_downloads=False)
                host_cache={}
                def route(r):
                    try:
                        u=r.request.url;p=urlparse(u)
                        if r.request.resource_type in ("media","websocket") or p.scheme!="https":return r.abort()
                        if not p.hostname or p.username or p.password or p.port not in (None,443):return r.abort()
                        if p.hostname not in host_cache:
                            try: validate_public_https(u);host_cache[p.hostname]=True
                            except Exception:host_cache[p.hostname]=False
                        if not host_cache[p.hostname]:return r.abort()
                        r.continue_()
                    except Exception:
                        try:r.abort()
                        except Exception:pass
                ctx.route("**/*",route)
                if hasattr(ctx,"route_web_socket"):ctx.route_web_socket("**/*",lambda ws:ws.close())
                page=ctx.new_page()
                try: page.goto(website,wait_until="domcontentloaded",timeout=22000)
                except Exception:
                    if not page.url.startswith("https://"):raise
                page.wait_for_timeout(1200)
                final=page.url
                if not same_host(website,final): raise ValueError("Browser redirected to another website; verify manually")
                validate_public_https(final)
                candidates=_v3_rank_page(page,short)
                results=[]
                for cand in candidates[:3]:
                    loc=page.locator(_V3_SELECT).nth(cand["i"])
                    # Prefer the real asset if it is accessible; otherwise capture the visible element.
                    if cand.get("src","").startswith("https://"):
                        try:
                            raw,src,ctype=fetch(cand["src"])
                            results.append((read_image(raw,ctype),src,"WEBSITE_RENDERED_IMAGE_URL"))
                            continue
                        except Exception:pass
                    try:
                        raw=loc.screenshot(type="png",omit_background=True,animations="disabled",timeout=5000)
                        im=read_image(raw,"image/png")
                        results.append((im,final,"WEBSITE_RENDERED_ELEMENT"))
                    except Exception:continue
                return results
            finally:browser.close()

def _v3_save_logo(row,work,im,logo,state,source,method):
    original=Path(work)/"originals"/f"group_{row['group']}"/f"{row['stt']:03d}.png"
    original.parent.mkdir(parents=True,exist_ok=True)
    orig=im.copy();orig.thumbnail((1200,1200),Image.Resampling.LANCZOS);orig.save(original)
    path=Path(work)/"logos"/f"group_{row['group']}"/f"{row['stt']:03d}.png"
    path.parent.mkdir(parents=True,exist_ok=True);logo.save(path)
    row.update(logo_file=str(path.relative_to(work)),logo_source=source,logo_method=method,
               original_file=str(original.relative_to(work)),background=state,
               logo_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),approved=False,
               status="REVIEW_BACKGROUND" if state=="BACKGROUND_UNRESOLVED" else "LOGO_REVIEW",
               error="Background not safely removed" if state=="BACKGROUND_UNRESOLVED" else "")
    return row

def _v3_seed_shinhan(row,work,width,height):
    if row["stt"]!=1 or row["short_name"]!="Shinhan Life Vietnam" or "SHINHAN LIFE" not in row["company"].upper():return None
    if not _V3_SEED or _V3_SEED.startswith("__"):return None
    im=read_image(base64.b64decode(_V3_ORIGINAL),"image/jpeg")
    logo=read_image(base64.b64decode(_V3_SEED),"image/png")
    if logo.size!=(width,height):logo,_=normalize(logo,width,height,ai_fallback=False)
    row.update(website="https://www.shinhanlifevn.com.vn",website_evidence="https://sanpham.shinhanlifevn.com.vn/shinhan-anvui",search_done=True)
    return _v3_save_logo(row,work,im,logo,"PREPARED_SAMPLE_REVIEW","https://sanpham.shinhanlifevn.com.vn/assets/images/logos/blueLogo-tran.png","VERIFIED_SAMPLE_CACHE")

def one_logo(row,work,width,height,ai_fallback=False):
    row=dict(row);website=row.get("website","");direct=row.get("logo_url","")
    seed=_v3_seed_shinhan(row,work,width,height)
    if seed:return seed
    errors=[]; candidates=[]; best=None
    if direct and (row.get("manual_override") or same_host(direct,website)):
        candidates.append(("url",direct,150))
    if website:
        try:
            raw,final,ctype=fetch(website,MAX_BYTES)
            if not same_host(website,final):raise ValueError("Website redirected to another domain; verify manually")
            row["website_final"]=final
            candidates.extend(_v3_static_html(raw,final,row.get("short_name","")))
        except Exception as exc:errors.append("Website: "+str(exc)[:130])
    def assess(im,source,method):
        nonlocal best
        logo,state=normalize(im,width,height,ai_fallback=ai_fallback)
        entry=(im,logo,state,source,method)
        if state!="BACKGROUND_UNRESOLVED":return _v3_save_logo(row,work,*entry)
        if best is None:best=entry
        return None
    visited=set()
    for kind,val,score in sorted(candidates,key=lambda x:x[2],reverse=True)[:10]:
        if (kind,val) in visited:continue
        visited.add((kind,val))
        try:
            got=assess(*_v3_decode_candidate(kind,val,website))
            if got:return got
        except Exception as exc:errors.append(str(exc)[:120])
        if len(visited)>=5:break
    if website:
        try:
            print(f"STT {row['stt']:03d}: HTML chưa đủ, mở website động trên Colab.",flush=True)
            for entry in _v3_browser_images(website,row.get("short_name","")):
                try:
                    got=assess(*entry)
                    if got:return got
                except Exception as exc:errors.append(str(exc)[:120])
        except Exception as exc:errors.append("Browser: "+str(exc)[:180])
    if best:return _v3_save_logo(row,work,*best)
    row.update(status="REVIEW_LOGO" if website else "REVIEW_WEBSITE",approved=False,error="; ".join(errors[-3:])[:400] or "Không tìm được logo rõ ràng từ website; cần nguồn khác")
    return row

# Fix the old preview grid intrinsic-size issue without touching logo pixels.
if "_V3_ORIGINAL_PREVIEW" not in globals():_V3_ORIGINAL_PREVIEW=preview_html

def preview_html(work,rows,start,end,embed=True):
    out=_V3_ORIGINAL_PREVIEW(work,rows,start,end,embed)
    out=out.replace('.logos .pic{height:78px;display:grid;place-items:center;', '.logos .pic{height:100px;min-height:100px;max-height:100px;display:flex;align-items:center;justify-content:center;overflow:hidden;')
    out=out.replace('.logos img{width:100%;height:100%;object-fit:contain}', '.logos .pic img{display:block;width:auto;height:auto;max-width:100%;max-height:100px;min-width:0;min-height:0;object-fit:contain;margin:0}')
    return out

print("Hotfix v3 loaded: website HTML + inline SVG + browser fallback. Checkpoint unchanged; no Gemini request.")

def run_one_click(start=1,end=5,confirm_all=False,width=750,height=300,workers=4,ai_fallback=True):
    """Search only unfinished rows, then download/clean logos and show review. No Canva writes here."""
    global rows,client
    if not 1<=start<=end:raise ValueError("Khoảng STT không hợp lệ")
    if end-start+1>10 and not confirm_all:
        raise ValueError("Chạy hơn 10 công ty: đặt confirm_all=True sau khi kiểm tra quota/billing Gemini.")
    # Restore the verified Shinhan cache before attempting another billable search.
    for i,r in enumerate(rows):
        if start<=r["stt"]<=end and not r.get("logo_file") and not any(r.get(k) for k in ("asset_id","asset_job_id","autofill_job_id","design_id")):
            seed=_v3_seed_shinhan(dict(r),work,width,height)
            if seed is not None:rows[i]=seed;save(work,rows)
    pending=[r for r in select(rows,start,end) if not r.get("search_done") and not any(r.get(k) for k in ("asset_id","asset_job_id","autofill_job_id","design_id"))]
    print(f"Bước 1/3 — Gemini: {len(pending)} website chưa tìm; bỏ qua website đã có.",flush=True)
    if pending:
        if globals().get("client") is None:
            from google import genai
            from google.colab import userdata
            import getpass
            try:key=userdata.get("GEMINI_API_KEY")
            except Exception:key=getpass.getpass("Gemini API key (ẩn): ")
            if not key:raise ValueError("Chưa có Gemini API key")
            client=genai.Client(api_key=key)
            del key
        run_search(work,rows,client,globals().get("MODEL","gemini-3.8-flash"),start,end,10,False)
    print("Bước 2/3 — Tải ảnh, xóa nền; dùng HTML/SVG và browser khi cần.",flush=True)
    rows=run_logos(work,rows,start,end,width,height,workers,False,ai_fallback)
    save_review(work,rows)
    print("Bước 3/3 — Hoàn thành. Chỉ hiện 10 công ty đầu trong khoảng; xem toàn bộ bằng ô 6A.",flush=True)
    summary(rows)
    from IPython.display import display,HTML
    display(HTML(preview_html(work,rows,start,min(end,start+9))))
    print("Chưa ghi lên Canva. Duyệt logo trước rồi chạy ô 8 sau khi đã kết nối Canva.")
