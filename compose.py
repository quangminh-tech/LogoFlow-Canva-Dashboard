"""Safe numbered page import and deterministic logo compositing."""
import io,json,re,zipfile,shutil,tempfile,csv,os
from pathlib import Path
from PIL import Image,ImageOps
import xlsxwriter
MAX_UPLOAD=160*1024*1024
MAX_PIXELS=20_000_000
ALLOWED={".png",".jpg",".jpeg",".webp"}

def get_mapping(files,rows,mode):
    ids=[r["stt"] for r in sorted(rows,key=lambda r:r["stt"])]
    found={}
    for n in files:
        p=Path(n)
        if p.suffix.lower() not in ALLOWED:continue
        m=re.search(r"(\d+)\s*\)?$",p.stem)
        if not m:raise ValueError("Tên ảnh phải kết thúc bằng số trang hoặc STT: "+p.name)
        num=int(m.group(1))
        if num in found:raise ValueError("Trùng số ảnh "+str(num))
        if mode=="page":
            if not 1<=num<=len(ids):raise ValueError("Số trang ngoài danh sách mục tiêu")
            stt=ids[num-1]
        elif mode=="stt":
            if num not in ids:raise ValueError("STT ngoài danh sách mục tiêu")
            stt=num
        else:raise ValueError("Chọn cách ghép hợp lệ")
        found[num]=(stt,n)
    if not found:raise ValueError("ZIP không có ảnh PNG/JPG/WebP")
    if mode=="page" and set(found)!=set(range(1,len(ids)+1)):
        raise ValueError("Chế độ số trang cần đủ ảnh 1–"+str(len(ids))+"; để test một phần hãy dùng tên ảnh theo STT")
    return sorted(found.values())

def open_image(source):
    with Image.open(source) as im:
        if im.format not in ("PNG","JPEG","WEBP") or im.width*im.height>MAX_PIXELS:raise ValueError("Ảnh không hợp lệ hoặc quá lớn")
        return ImageOps.exif_transpose(im).convert("RGBA")

def import_cards(work,src,rows,mode):
    """No path extraction: only raster images decoded to safe STT filenames."""
    work=Path(work)
    with tempfile.TemporaryDirectory(dir=work) as td:
        stage=Path(td)/"cards";stage.mkdir()
        with zipfile.ZipFile(src) as z:
            members=z.infolist()
            if len(members)>3000 or sum(x.file_size for x in members)>360*1024*1024:raise ValueError("ZIP quá lớn")
            files=[x.filename for x in members if not x.is_dir() and Path(x.filename).suffix.lower() in ALLOWED and "__MACOSX" not in x.filename]
            if len(files)!=len(set(files)):raise ValueError("Trùng tên ảnh ZIP")
            mapping=get_mapping(files,rows,mode)
            meta=[]
            for stt,name in mapping:
                with z.open(name) as f:
                    im=open_image(f)
                    im.save(stage/f"{stt}.png")
                meta.append({"stt":stt,"source":Path(name).name,"width":im.width,"height":im.height})
        old=work/"cards";backup=work/"cards.old"
        if backup.exists():shutil.rmtree(backup)
        if old.exists():old.rename(backup)
        try:
            stage.rename(old)
            tmp=work/"cards.tmp";tmp.write_text(json.dumps(meta,ensure_ascii=False));tmp.replace(work/"cards.json")
        except Exception:
            if old.exists():shutil.rmtree(old)
            if backup.exists():backup.rename(old)
            raise
        if backup.exists():shutil.rmtree(backup)
    return meta

def cards_meta(work):
    p=Path(work)/"cards.json"
    return json.loads(p.read_text()) if p.exists() else []

def overlay(card,logo,box):
    x,y,w,h=box
    if not all(isinstance(a,(int,float)) for a in box) or x<0 or y<0 or w<=0 or h<=0 or x+w>1.000001 or y+h>1.000001:raise ValueError("Vùng logo không hợp lệ")
    card=card.convert("RGBA");logo=logo.convert("RGBA")
    W,H=card.size
    x,y,w,h=round(x*W),round(y*H),max(1,round(w*W)),max(1,round(h*H))
    w=min(w,W-x);h=min(h,H-y)
    if w<1 or h<1:raise ValueError("Vùng logo quá nhỏ")
    bb=logo.getchannel("A").getbbox()
    if not bb:raise ValueError("Logo trong suốt rỗng")
    logo=logo.crop(bb);logo.thumbnail((w,h),Image.Resampling.LANCZOS)
    # Upscale if source smaller to fill the defined box without changing proportion.
    scale=min(w/logo.width,h/logo.height)
    if scale>1:logo=logo.resize((max(1,round(logo.width*scale)),max(1,round(logo.height*scale))),Image.Resampling.LANCZOS)
    card.alpha_composite(logo,(x+(w-logo.width)//2,y+(h-logo.height)//2))
    return card

def bulk_xlsx(work,rows,validate):
    approved=[r for r in rows if r.get("approved")]
    if not approved:raise ValueError("Chưa có logo được duyệt")
    out=io.BytesIO();book=xlsxwriter.Workbook(out,{"in_memory":True,"strings_to_formulas":False,"strings_to_urls":False})
    ws=book.add_worksheet("Bulk Create")
    ws.write_row(0,0,["STT","company_name","customer_logo"])
    ws.set_column("A:A",12);ws.set_column("B:B",45);ws.set_column("C:C",40)
    for i,r in enumerate(approved,1):
        path=validate(work,r)
        ws.write_number(i,0,r["stt"]);ws.write_string(i,1,r["short_name"]);ws.set_row(i,72)
        ws.embed_image(i,2,str(path),{"description":r["short_name"]})
    book.close();out.seek(0);return out
