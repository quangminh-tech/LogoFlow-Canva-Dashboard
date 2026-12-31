import React, {useState,useRef} from "react";
import {upload} from "@canva/asset";
import {openDesign} from "@canva/design";

type Item={stt:number;page:number;name:string;width?:number;height?:number;data?:string};
type Pack={version:number;start:number;page_count:number;items:Item[]};
type Box={x:number;y:number;w:number;h:number};
const norm=(s:string)=>s.normalize("NFKD").replace(/\p{M}/gu,"").toLowerCase().replace(/[^a-z0-9]+/g,"");
function parsePack(raw:string):Pack{
  const p=JSON.parse(raw) as Pack;
  if(p.version!==1||p.start!==161||!Array.isArray(p.items)||p.page_count!==p.items.length||p.items.length>300||!p.items.length) throw Error("Gói không hợp lệ");
  let last=160;
  p.items.forEach((r,i)=>{
    if(!Number.isInteger(r.stt)||r.stt<=last||r.page!==i+1||typeof r.name!=="string"||!r.name)throw Error("STT / trang không hợp lệ");
    last=r.stt;
    if(r.data&&(!r.data.startsWith("data:image/png;base64,")||!r.width||!r.height||r.width>3000||r.height>3000))throw Error("Ảnh không hợp lệ");
  });
  return p;
}
function calc(b:Box,pw:number,ph:number,lw:number,lh:number){
  const w=b.w*pw,h=b.h*ph,k=Math.min(w/lw,h/lh);
  return {left:b.x*pw+(w-lw*k)/2,top:b.y*ph+(h-lh*k)/2,width:lw*k,height:lh*k};
}
export const App=()=>{
  const [pack,setPack]=useState<Pack|null>(null);
  // Starting estimate only; user must calibrate from actual page.
  const [box,setBox]=useState<Box>({x:.115,y:.045,w:.13,h:.085});
  const [status,setStatus]=useState("Nạp gói JSON từ LogoFlow.");
  const [busy,setBusy]=useState(false),[ok,setOk]=useState(false),[checked,setChecked]=useState(false);
  const [plan,setPlan]=useState<{id:string;page:number;stt:number;match:boolean}[]>([]);
  const [testPage,setTestPage]=useState(1),[allow,setAllow]=useState(false);
  const done=useRef(new Set<string>()),lock=useRef(false);
  const validBox=Object.values(box).every(Number.isFinite)&&box.x>=0&&box.y>=0&&box.w>0&&box.h>0&&box.x+box.w<=1&&box.y+box.h<=1;
  const read=async(file?:File)=>{
    if(!file||busy)return;
    try{if(file.size>40*1024*1024)throw Error("Gói quá lớn");const p=parsePack(await file.text());setPack(p);setPlan([]);setChecked(false);setOk(false);setStatus("Đã nạp "+p.items.filter(x=>x.data).length+" logo đã duyệt.");done.current.clear()}catch(e){setStatus(String(e))}
  };
  const inspect=async()=>{
    if(!pack||lock.current)return;lock.current=true;setBusy(true);setChecked(false);setOk(false);
    try{
      const rows:typeof plan=[];
      await openDesign({type:"all_pages"},async session=>{
        const refs=session.pageRefs.toArray();if(refs.length!==pack.page_count)throw Error("Số trang Canva khác gói: "+refs.length+" / "+pack.page_count);
        for(const row of pack.items){
          const ref=refs[row.page-1];if(ref.type!=="absolute"||ref.locked)throw Error("Trang "+row.page+" không chỉnh sửa được");
          const result=await session.helpers.openPage(ref,async p=>{
            if(p.page.type!=="absolute"||!p.page.dimensions)throw Error("Trang không có kích thước cố định");
            const texts:string[]=[];p.page.elements.forEach(e=>{if(e.type==="text")texts.push(e.text.readPlaintext())});
            rows.push({id:String(p.page.id),page:row.page,stt:row.stt,match:norm(row.name).length>0&&norm(texts.join(" ")).includes(norm(row.name))});
          });
          if(result.status!=="executed")throw Error("Không đọc được trang "+row.page);
        }
      });
      setPlan(rows);setChecked(true);setStatus("Kiểm tra "+rows.length+" trang. "+rows.filter(x=>!x.match).length+" trang chưa đối chiếu được tên bằng text; xem thủ công.");
    }catch(e){setStatus(String(e))}finally{lock.current=false;setBusy(false)}
  };
  const apply=async(test:boolean)=>{
    if(!pack||!checked||!ok||!validBox||lock.current)return;
    if(plan.some(x=>!x.match)&&!allow){setStatus("Đối chiếu tên chưa đạt. Kiểm tra từng trang rồi xác nhận.");return}
    const chosen=pack.items.filter(r=>r.data&&(!test||r.page===testPage)&&!done.current.has(plan[r.page-1]?.id));
    if(!chosen.length){setStatus("Không có logo mới trong phạm vi.");return}
    lock.current=true;setBusy(true);let changed:string[]=[];
    try{
      // Upload before opening editing session. No external server or token.
      const uploaded=new Map<number,Awaited<ReturnType<typeof upload>>>();
      for(const [i,r] of chosen.entries()){
        setStatus("Đang tải logo "+(i+1)+"/"+chosen.length);
        uploaded.set(r.stt,await upload({type:"image",mimeType:"image/png",url:r.data!,thumbnailUrl:r.data!,aiDisclosure:"none"}));
      }
      await openDesign({type:"all_pages"},async session=>{
        const refs=session.pageRefs.toArray();if(refs.length!==pack.page_count)throw Error("Số trang đã thay đổi");
        for(const r of chosen){
          const ref=refs[r.page-1];if(ref.type!=="absolute"||ref.locked)throw Error("Trang bị khóa");
          const result=await session.helpers.openPage(ref,async p=>{
            if(p.page.type!=="absolute"||!p.page.dimensions||String(p.page.id)!==plan[r.page-1].id)throw Error("Thứ tự hoặc thiết kế đã thay đổi. Kiểm tra lại.");
            const {width,height}=p.page.dimensions;const pos=calc(box,width,height,r.width!,r.height!);
            const asset=uploaded.get(r.stt);if(!asset)throw Error("Thiếu asset");
            const rect=p.helpers.elementStateBuilder.createRectElement({...pos,fill:{mediaContainer:{type:"image",imageRef:asset.ref,flipX:false,flipY:false}}});
            p.page.elements.insertAfter(undefined,rect);changed.push(String(p.page.id));
          });
          if(result.status!=="executed")throw Error("Trang không thể chỉnh sửa: "+r.page);
        }
        await session.sync();
      });
      changed.forEach(id=>done.current.add(id));setStatus("Đã đồng bộ "+changed.length+" trang. Kiểm tra ngay trên Canva.");
    }catch(e){setStatus("Lỗi / trạng thái đồng bộ chưa chắc chắn: "+String(e)+". Không bấm chạy lại trước khi kiểm tra Canva.");setOk(false);setChecked(false)}finally{lock.current=false;setBusy(false)}
  };
  return <div style={{padding:14,display:"grid",gap:12,fontFamily:"sans-serif",fontSize:14}}>
    <h2 style={{margin:0}}>LogoFlow · 161–END</h2>
    <p style={{margin:0}}>Mở BẢN SAO của thiết kế 161–END. Không đổi thứ tự trang.</p>
    <input type="file" accept=".json" disabled={busy} onChange={e=>void read(e.target.files?.[0])}/>
    <button disabled={!pack||busy} onClick={()=>void inspect()}>1. Kiểm tra số trang và tên</button>
    {pack&&<div style={{maxHeight:160,overflow:"auto"}}>{pack.items.map(r=><div key={r.stt}>{r.page} → {r.stt} · {r.name} {r.data?"✓":"(bỏ qua)"} {checked&&!plan[r.page-1]?.match?"⚠":""}</div>)}</div>}
    <strong>2. Vùng logo (theo % trang)</strong>
    <div style={{display:"grid",gridTemplateColumns:"1fr 1fr",gap:8}}>{(["x","y","w","h"] as const).map((k,i)=><label key={k}>{["Trái","Trên","Rộng","Cao"][i]} %<input style={{width:"100%"}} type="number" min="0" max="100" step=".1" disabled={busy} value={Number((100*box[k]).toFixed(3))} onChange={e=>{setBox({...box,[k]:Number(e.target.value)/100});setOk(false)}}/></label>)}</div>
    <div style={{position:"relative",aspectRatio:"16 / 9",background:"#e9eef5",border:"1px solid #aaa"}}><span style={{position:"absolute",top:"5%",left:"5%",fontWeight:"bold"}}>FPT*</span><span style={{position:"absolute",left:box.x*100+"%",top:box.y*100+"%",width:box.w*100+"%",height:box.h*100+"%",outline:"2px solid #ed5c31",background:"#fff"}}/></div>
    <small>* Sơ đồ minh họa, không phải ảnh Canva thật. Canh thử một trang trước.</small>
    {checked&&plan.some(x=>!x.match)&&<label><input type="checkbox" checked={allow} onChange={e=>setAllow(e.target.checked)}/> Tôi đã kiểm tra thủ công tất cả trang báo ⚠.</label>}
    <label><input type="checkbox" checked={ok} disabled={!checked||busy} onChange={e=>setOk(e.target.checked)}/> Đây là bản sao, thứ tự trang đúng, chưa chèn logo trùng.</label>
    <label>Trang thử <input type="number" min={1} max={pack?.page_count||1} value={testPage} disabled={busy} onChange={e=>setTestPage(Number(e.target.value))}/></label>
    <button disabled={!checked||!ok||!validBox||busy} onClick={()=>void apply(true)}>3. Chèn thử một trang</button>
    <button disabled={!checked||!ok||!validBox||busy} onClick={()=>void apply(false)}>4. Chèn toàn bộ logo đã duyệt</button>
    <p role="status" style={{whiteSpace:"pre-wrap",margin:0}}>{status}</p>
    <small>Không chạy lại sau reload nếu chưa kiểm tra logo đã chèn. Chạy thử sai vị trí: hoàn tác hoặc dùng bản sao mới.</small>
  </div>
};
export default App;
