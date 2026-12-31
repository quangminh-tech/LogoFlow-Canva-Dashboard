import os, tempfile, unittest, io, json, zipfile, time
from pathlib import Path
from unittest.mock import patch
os.environ["ALLOW_LOCAL_DEV"]="true"
os.environ["DATA_DIR"]=tempfile.mkdtemp()
from fastapi.testclient import TestClient
from openpyxl import Workbook
from PIL import Image
import app

def sheet():
    w=Workbook();s=w.active;s.append(["STT","Tên công ty","Tên viết tắt"])
    for n in range(1,209):s.append([n,"Company "+str(n),"Co "+str(n)])
    b=io.BytesIO();w.save(b);return b.getvalue()

def png(size,rect=None):
    im=Image.new("RGBA",size,(255,255,255,255) if not rect else (0,0,0,0))
    if rect:im.paste((255,0,0,255),rect)
    b=io.BytesIO();im.save(b,format="PNG");return b.getvalue()
def archive(entries):
    b=io.BytesIO()
    with zipfile.ZipFile(b,"w") as z:
        for k,v in entries.items():z.writestr(k,v)
    return b.getvalue()
class AppTests(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory();app.DATA=Path(self.t.name);app.JOB.update(running=False,stage="idle",done=0,total=0,error="",message="",logs=[])
        self.c=TestClient(app.app);self.h={"X-Dashboard":"1"}
        self.assertEqual(self.post_file("/api/upload","companies.xlsx",sheet()).status_code,200)
    def tearDown(self):self.t.cleanup()
    def post_file(self,url,name,raw):return self.c.post(url,headers=self.h,files={"file":(name,raw)})
    def wait(self):
        for _ in range(150):
            st=self.c.get("/api/state").json()
            if not st["job"]["running"]:return st
            time.sleep(.05)
        self.fail("job timeout")
    def test_scope_and_auth(self):
        s=self.c.get("/api/state").json();self.assertEqual(s["counts"]["total"],48);self.assertEqual(s["scope"]["end"],208)
        self.assertEqual(self.c.post("/api/run",headers=self.h,json={"start":160}).status_code,400)
        self.assertEqual(self.c.post("/api/approve",headers=self.h,json={"ids":[160]}).status_code,400)
        with patch.object(app,"PASSWORD","strong-test-password"):
            self.assertEqual(self.c.get("/api/state").status_code,401)
            self.assertEqual(self.c.get("/api/state",auth=("admin","strong-test-password")).status_code,200)
    def test_claude_run_pack_xlsx_overlay(self):
        raw=archive({"160.png":png((80,40),(5,5,75,35)),"161-Co 161.png":png((80,40),(5,5,75,35)),"162-Co 162.png":png((80,40),(5,5,75,35)),"manifest.csv":"STT,company_name,website,logo_url,filename,status\n161,Co 161,,,161-Co 161.png,OK\n162,Co 162,,,162-Co 162.png,OK\n"})
        res=self.post_file("/api/claude","logos.zip",raw);self.assertEqual(res.status_code,200,res.text)
        with patch.object(app.e,"run_search",side_effect=AssertionError("AI called")),patch.object(app.e,"one_logo",side_effect=AssertionError("Network called")):
            r=self.c.post("/api/run",headers=self.h,json={"ai":False,"workers":2});self.assertEqual(r.status_code,200,r.text);s=self.wait()
        self.assertEqual(s["counts"]["logos"],2,s["job"]);self.assertEqual(s["counts"]["approved"],0)
        r=self.c.post("/api/approve",headers=self.h,json={"ids":[161]});self.assertEqual(r.status_code,200,r.text)
        pack=self.c.get("/api/download/canva-pack").json();self.assertEqual(pack["page_count"],48);self.assertEqual(pack["items"][0]["page"],1);self.assertTrue(pack["items"][0]["data"].startswith("data:image/png"));self.assertNotIn("data",pack["items"][1]);self.assertEqual(pack["items"][-1]["stt"],208)
        x=self.c.get("/api/download/bulk-xlsx");self.assertEqual(x.status_code,200,x.text[:20])
        with zipfile.ZipFile(io.BytesIO(x.content)) as z:
            self.assertTrue(any(a.startswith("xl/richData/") for a in z.namelist()));self.assertTrue(any(a.startswith("xl/media/") for a in z.namelist()))
        # page 1 maps to 161; test partial STT files. Only approved row exported.
        cards=archive({"card-161.png":png((200,100)),"card-162.png":png((200,100))})
        self.assertEqual(self.post_file("/api/cards?mode=stt","cards.zip",cards).status_code,200)
        out=self.c.post("/api/compose",headers=self.h,json={"x":.1,"y":.1,"w":.3,"h":.25});self.assertEqual(out.status_code,200,out.text[:150])
        with zipfile.ZipFile(io.BytesIO(out.content)) as z:
            self.assertIn("161.png",z.namelist());self.assertNotIn("162.png",z.namelist());im=Image.open(io.BytesIO(z.read("161.png")));self.assertEqual(im.size,(200,100));self.assertEqual(im.getpixel((50,22)),(255,0,0,255));self.assertEqual(im.getpixel((0,0)),(255,255,255,255))
        self.assertTrue(all(r["status"]=="NEW" for r in app.rows_read()[:160]))
        # source import doesn't overwrite approved item
        repeat=self.post_file("/api/claude","logos.zip",raw).json()
        self.assertEqual(repeat["skipped_approved"],1)
        self.assertEqual(repeat["skipped_ready"],1)
        # checkpoint while job flagged running should preserve committed results
        app.JOB.update(running=True,stage="logos",done=2,total=3);app.persist_job()
        recovered=app.recovered_job(app.DATA)
        self.assertFalse(recovered["running"]);self.assertEqual(recovered["stage"],"interrupted")
        checkpoint=self.c.get("/api/download/checkpoint");self.assertEqual(checkpoint.status_code,200)
        app.JOB["running"]=False
        with tempfile.TemporaryDirectory() as fresh,patch.object(app,"DATA",Path(fresh)):
            res=self.post_file("/api/import","checkpoint.zip",checkpoint.content)
            self.assertEqual(res.status_code,200,res.text)
            self.assertEqual(self.c.get("/api/state").json()["counts"]["logos"],2)
            self.assertEqual(self.c.get("/api/state").json()["job"]["stage"],"interrupted")
            with patch.object(app,"local_or_web",side_effect=AssertionError("Must skip existing logos")) as process:
                self.assertEqual(self.c.post("/api/run",headers=self.h,json={"ai":False,"retry_missing":True}).status_code,200)
                self.wait()
                process.assert_not_called()
    def test_approve_all_across_pages(self):
        logos={f"{i}-Co {i}.png":png((80,40),(5,5,75,35)) for i in range(161,184)}
        self.assertEqual(self.post_file("/api/claude","logos.zip",archive(logos)).status_code,200)
        self.assertEqual(self.c.post("/api/run",headers=self.h,json={"ai":False,"workers":2}).status_code,200)
        self.wait()
        rows=self.c.get("/api/state").json()["rows"]
        ready=[r["stt"] for r in rows if r["has_logo"] and not r["approved"]]
        self.assertEqual(len(ready),23)
        res=self.c.post("/api/approve",headers=self.h,json={"ids":ready+[184],"approved":True})
        self.assertEqual(res.status_code,200,res.text)
        self.assertEqual(res.json()["changed"],23)
        self.assertEqual(res.json()["skipped"],[184])
        self.assertEqual(self.c.get("/api/state").json()["counts"]["approved"],23)
        self.assertTrue(app.rows_read()[182]["approved"])
        self.assertFalse(app.rows_read()[183]["approved"])
    def test_csv_and_invalid_page(self):
        res=self.post_file("/api/claude","sources.csv",b"STT,company_name,website,logo_url\n161,Co 161,https://example.com,https://example.com/logo.png\n")
        self.assertEqual(res.status_code,200,res.text)
        self.assertEqual(app.rows_read()[160]["logo_url"],"https://example.com/logo.png")
        self.assertEqual(self.post_file("/api/cards?mode=page","a.zip",archive({"1.png":png((100,100))})).status_code,400)
        self.assertEqual(self.post_file("/api/claude","bad.csv",b"STT,company_name,logo_url\n161,Wunder,https://example.com/logo.png").status_code,400)
if __name__=="__main__":unittest.main()
