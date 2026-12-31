import os,io,time,tempfile,unittest,zipfile
from pathlib import Path
from unittest.mock import patch
from openpyxl import Workbook
from PIL import Image
from fastapi.testclient import TestClient
os.environ["ALLOW_LOCAL_DEV"]="true"
os.environ["DATA_DIR"]=tempfile.mkdtemp()
import app

def spreadsheet():
    wb=Workbook();s=wb.active;s.title="Companies";s.append(["STT","Tên công ty","Tên viết tắt"])
    s.append([1,"CÔNG TY TNHH BẢO HIỂM SHINHAN LIFE VIỆT NAM","Shinhan Life Vietnam"])
    for i in range(2,6):s.append([i,f"Test Company {i}",f"Test{i}"])
    b=io.BytesIO();wb.save(b);return b.getvalue()

def wait(c):
    for _ in range(200):
        s=c.get("/api/state").json()
        if not s["job"]["running"]:return s
        time.sleep(.025)
    raise AssertionError("Job didn't finish")

class TestDashboard(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)
        app.DATA=self.path
        self.scope=app.SCOPE_START;app.SCOPE_START=1
        app.TOK.clear();app.OAUTH.clear()
        app.JOB.update(running=False,stage="idle",done=0,total=0,message="",error="",logs=[])
        self.c=TestClient(app.app);self.h={"X-Dashboard":"1"}
    def tearDown(self):app.SCOPE_START=self.scope;self.tmp.cleanup()
    def upload(self):
        r=self.c.post("/api/upload",headers=self.h,files={"file":("companies.xlsx",spreadsheet())})
        self.assertEqual(r.status_code,200,r.text)
    def test_auth(self):
        with patch.object(app,"PASSWORD","strong-test-password"):
            self.assertEqual(self.c.get("/").status_code,401)
            self.assertEqual(self.c.get("/healthz").status_code,200)
            self.assertEqual(self.c.get("/api/state",auth=("admin","strong-test-password")).status_code,200)
        self.assertEqual(self.c.post("/api/upload",files={"file":("companies.xlsx",spreadsheet())}).status_code,403)
    def test_lifecycle(self):
        self.upload()
        self.assertEqual(self.c.get("/api/state").json()["counts"]["total"],5)
        rs=app.rows_read()
        for r in rs:r.update(website="https://example.com",search_done=True)
        app.e.save(self.path,rs)
        def mock_logo(row,work,width,height,ai):
            im=Image.new("RGBA",(100,50),(0,0,0,0));im.paste((255,0,0,255),(10,10,90,40))
            logo,st=app.e.normalize(im)
            return app.e._v3_save_logo(dict(row),work,im,logo,st,"https://example.com/logo.png","MOCK")
        with patch.object(app.e,"one_logo",side_effect=mock_logo),patch.object(app.e,"run_search",side_effect=AssertionError("Repeated Gemini")):
            r=self.c.post("/api/run",headers=self.h,json={"start":1,"end":5,"workers":2})
            self.assertEqual(r.status_code,200,r.text)
            state=wait(self.c)
        self.assertEqual(state["counts"]["logos"],5,state)
        self.assertEqual(state["counts"]["approved"],0)
        self.assertEqual(self.c.get("/api/logo/1/processed").status_code,200)
        self.assertEqual(self.c.post("/api/approve",headers=self.h,json={"ids":[1,2]}).status_code,200)
        self.assertEqual(self.c.get("/api/state").json()["counts"]["approved"],2)
        rs=app.rows_read();rs[2]["background"]="BACKGROUND_UNRESOLVED";app.e.save(self.path,rs)
        self.c.post("/api/approve",headers=self.h,json={"ids":[3]})
        self.assertFalse(app.rows_read()[2]["approved"])
        # Canva: preserve approval gate, no live call.
        app.TOK.update(access_token="private-test-token",expires=time.time()+3000)
        self.assertNotIn("private-test-token",self.c.get("/api/state").text)
        def fake_canva(work,rs,token,start,end,*args):
            self.assertEqual(token,"private-test-token")
            r=next(x for x in rs if x["stt"]==start);assert r["approved"]
            r.update(status="CREATED",design_id=f"mock-{start}",design_url="https://canva.com/design/mock/edit")
            app.e.save(work,rs)
        with patch.object(app.e,"run_canva",side_effect=fake_canva),patch.object(app.STOP,"wait",return_value=False):
            r=self.c.post("/api/canva",headers=self.h,json={"start":1,"end":5,"template":"TEMPLATE","confirm":True})
            self.assertEqual(r.status_code,200,r.text);s=wait(self.c)
        self.assertEqual(s["counts"]["created"],2,s)
        raw=self.c.get("/api/download/checkpoint").content
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.assertIn("state.json",z.namelist());self.assertNotIn("token",str(z.namelist()))
        with tempfile.TemporaryDirectory() as d:
            with patch.object(app,"DATA",Path(d)):
                r=self.c.post("/api/import",headers=self.h,files={"file":("checkpoint.zip",raw)})
                self.assertEqual(r.status_code,200,r.text)
                self.assertEqual(self.c.get("/api/state").json()["counts"]["created"],2)
    def test_concurrency(self):
        import threading
        event=threading.Event()
        def slow():
            event.wait(3)
        app.start_job(slow,"logos")
        with self.assertRaises(Exception):app.start_job(slow,"logos")
        self.assertEqual(self.c.post("/api/stop",headers=self.h,json={}).status_code,200)
        self.assertTrue(app.STOP.is_set())
        event.set();wait(self.c)
    def test_161_end_automatic_scope(self):
        import sys,types,csv
        app.SCOPE_START=161
        wb=Workbook();sheet=wb.active;sheet.append(["STT","Tên công ty","Tên viết tắt"])
        for n in range(1,209):sheet.append([n,f"Company {n}",f"Co {n}"])
        b=io.BytesIO();wb.save(b)
        r=self.c.post("/api/upload",headers=self.h,files={"file":("companies.xlsx",b.getvalue())})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()["total"],48)
        state=self.c.get("/api/state").json()
        self.assertEqual(state["scope"],{"start":161,"end":208,"input_total":208})
        self.assertEqual([x["stt"] for x in state["rows"]],list(range(161,209)))
        self.assertEqual(self.c.post("/api/run",headers=self.h,json={"start":1,"end":208,"confirm":True}).status_code,400)
        self.assertEqual(self.c.post("/api/approve",headers=self.h,json={"ids":[1]}).status_code,400)
        self.assertEqual(self.c.post("/api/canva",headers=self.h,json={"start":160,"end":208,"confirm":True,"template":"TEST"}).status_code,400)
        calls=[]
        def fake_search(work,rows,client,model,start,end,*args):
            calls.append((start,end))
            for row in rows:
                if start<=row["stt"]<=end:row.update(website="https://example.com",search_done=True)
            app.e.save(work,rows)
        logos=[]
        def fake_logo(row,work,width,height,ai):
            logos.append(row["stt"])
            return dict(row,status="REVIEW_LOGO")
        google=types.ModuleType("google");google.genai=types.SimpleNamespace(Client=lambda **k:object())
        with patch.dict(sys.modules,{"google":google}),patch.dict(os.environ,{"GEMINI_API_KEY":"mock"}),patch.object(app.e,"run_search",side_effect=fake_search),patch.object(app.e,"one_logo",side_effect=fake_logo):
            # Omit start/end: auto bounds are resolved on backend.
            r=self.c.post("/api/run",headers=self.h,json={"confirm":True,"workers":4})
            self.assertEqual(r.status_code,200,r.text)
            result=wait(self.c)
        self.assertEqual(result["job"]["stage"],"done",result["job"])
        self.assertEqual(calls,[(161,170),(171,180),(181,190),(191,200),(201,208)])
        self.assertEqual(sorted(logos),list(range(161,209)))
        self.assertTrue(all(r["status"]=="NEW" and not r.get("search_done") for r in app.rows_read()[:160]))
        rows=list(csv.DictReader(io.StringIO(self.c.get("/api/download/manifest").content.decode("utf-8-sig"))))
        self.assertEqual([int(r["stt"]) for r in rows],list(range(161,209)))
        self.assertEqual(app.scope_bounds([{"stt":160},{"stt":161},{"stt":219}]),(161,219))

    def test_oauth_state(self):
        with patch.object(app,"ID","client"),patch.object(app,"SECRET","private-secret"),patch.object(app,"BASE","https://example.com"):
            r=self.c.get("/oauth/canva/start",follow_redirects=False);self.assertEqual(r.status_code,307)
            self.assertIn("code_challenge=",r.headers["location"])
            state=next(iter(app.OAUTH))
            with patch.object(app,"oauth_exchange") as ex:
                self.assertEqual(self.c.get("/oauth/canva/callback?state=bad&code=x",follow_redirects=False).status_code,400)
                self.assertEqual(self.c.get("/oauth/canva/callback",params={"state":state,"code":"abc"},follow_redirects=False).status_code,303)
                self.assertEqual(ex.call_count,1)
                self.assertEqual(self.c.get("/oauth/canva/callback",params={"state":state,"code":"abc"},follow_redirects=False).status_code,400)

if __name__=="__main__":unittest.main()
