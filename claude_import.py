"""Import Claude's CSV and ZIP assets; never send data to Claude."""
import csv,io,re,zipfile,mimetypes
from pathlib import Path
MAX_ZIP=100*1024*1024
EXT={".png",".jpg",".jpeg",".webp",".svg"}

def read_manifest(raw,rows):
    table=csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    if not table.fieldnames or not {"stt","logo_url"}.issubset({x.strip().lower() for x in table.fieldnames}):
        raise ValueError("CSV cần STT, logo_url (có thể trống), website, filename, status")
    valid={r["stt"]:r for r in rows}
    result={}
    for line in table:
        v={str(k).strip().lower():str(val or "").strip() for k,val in line.items() if k}
        if not v.get("stt"):continue
        stt=int(v["stt"])
        if stt<161:continue
        if stt not in valid:raise ValueError(f"STT {stt} không có trong Excel")
        if stt in result:raise ValueError(f"Trùng STT {stt}")
        name=v.get("company_name","")
        fold=lambda x:" ".join(x.casefold().split())
        if name and fold(name) not in (fold(valid[stt]["company"]),fold(valid[stt]["short_name"])):
            raise ValueError(f"STT {stt}: tên công ty khác Excel; kiểm tra lại CSV")
        result[stt]=v
    return result

def import_source(work,rows,raw,engine,is_zip):
    work=Path(work); valid={r["stt"]:r for r in rows if r["stt"]>=161}
    if not valid:raise ValueError("Nạp Excel trước")
    z=None; manifest={}; assets={}
    if is_zip:
        z=zipfile.ZipFile(io.BytesIO(raw))
        members=[m for m in z.infolist() if not m.is_dir()]
        if len(members)>1000 or sum(m.file_size for m in members)>200*1024*1024:raise ValueError("ZIP quá lớn")
        if len({m.filename for m in members})!=len(members):raise ValueError("ZIP trùng tên")
        csvs=[m for m in members if Path(m.filename).suffix.lower()==".csv" and "__MACOSX" not in m.filename]
        if len(csvs)>1:raise ValueError("ZIP chỉ nên có một CSV")
        if csvs:manifest=read_manifest(z.read(csvs[0]),valid.values())
        for m in members:
            p=Path(m.filename)
            if "__MACOSX" in m.filename or p.suffix.lower() not in EXT:continue
            # Explicit manifest filename wins; otherwise use STT prefix.
            ids=[n for n,v in manifest.items() if v.get("filename") and Path(v["filename"]).name==p.name]
            match=re.match(r"^\s*(\d+)(?:\D|$)",p.stem)
            n=ids[0] if len(ids)==1 else int(match.group(1)) if match else None
            if n is None:raise ValueError("Tên file phải bắt đầu bằng STT: "+p.name)
            if n<161:continue
            if n not in valid:raise ValueError(f"STT {n} không có trong Excel")
            if n in assets:raise ValueError(f"Nhiều file logo STT {n}")
            if m.file_size>12*1024*1024:raise ValueError(f"Logo {n} quá lớn")
            assets[n]=(m,mimetypes.guess_type(p.name)[0] or "image/png")
    else:manifest=read_manifest(raw,valid.values())
    if not manifest and not assets:raise ValueError("Không có logo/nguồn trong phạm vi")
    # Store approved originals untouched. Imported files are staged for run, not yet approved.
    updated=0;skipped=0;skipped_ready=0; errors=[]
    for n in sorted(set(manifest)|set(assets)):
        r=valid[n]
        if r.get("approved"):skipped+=1;continue
        if r.get("logo_file") and engine.background_ready(r):
            try:
                engine.validate_logo(work,r)
                skipped_ready+=1;continue
            except Exception:pass
        v=manifest.get(n,{})
        if v:
            for k in ("website","logo_url"):
                u=v.get(k,"")
                if u:
                    if not u.startswith("https://"):errors.append(f"{n}: {k} không phải HTTPS");continue
                    r[k]=u
        if n in assets:
            m,ctype=assets[n]
            try:
                im=engine.read_image(z.read(m),ctype)
                path=work/"incoming"/f"{n}.png";path.parent.mkdir(exist_ok=True)
                im.save(path)
                r["import_file"]=str(path.relative_to(work))
            except Exception as exc:errors.append(f"{n}: file ảnh lỗi ({type(exc).__name__})")
        if r.get("import_file") or r.get("logo_url") or r.get("website"):
            for k in ("logo_file","original_file","logo_sha256","background"):r.pop(k,None)
            r.update(status="WEBSITE_CANDIDATE",search_done=True,manual_override=True,approved=False,error="")
        else:r.update(status="REVIEW_WEBSITE",error="Claude chưa tìm được nguồn")
        updated+=1
    if z:z.close()
    engine.save(work,rows)
    return {"imported":updated,"skipped_approved":skipped,"skipped_ready":skipped_ready,"errors":errors}
