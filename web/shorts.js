"use strict";
const $=id=>document.getElementById(id);
let token="",p=null,assets={},jobs=[],timer,writer=Promise.resolve(),revision=0,telegram=false,loading=false;
const ext=f=>f.split(".").pop();
const match=(f,k)=>({video:["mp4","mov","webm"],image:["png","jpg","jpeg","webp"],audio:["wav","flac","mp3","m4a","ogg"]}[k]||[]).includes(ext(f));
const id=()=>crypto.randomUUID().replaceAll("-","");
function el(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;}
function message(text,error=false){$("message").textContent=text;$("message").className=error?"danger":"";}
async function request(url,data,opt={}){
 const headers={...opt.headers}; let method=data===undefined?"GET":"POST", body=data;
 if(method==="POST"){headers["X-Studio-Token"]=token;if(!opt.raw){headers["Content-Type"]="application/json";body=JSON.stringify(data);}}
 const r=await fetch(url,{method,headers,body,cache:"no-store"});
 const result=await r.json();
 if(!r.ok)throw Error(result.error||r.statusText);return result;
}
const route=(op="")=>"/api/shorts/"+p.id+(op?"/"+op:"");
const media=f=>"/media/shorts/"+p.id+"/"+f;
const guard=fn=>async (...args)=>{try{await fn(...args);}catch(e){message(e.message,true);}};
function btn(text,fn,css){const n=el("button",text,css);n.type="button";n.onclick=guard(async()=>{n.disabled=true;try{await fn();}finally{n.disabled=false;}});return n;}
function flush(){
 clearTimeout(timer);if(!p)return writer;
 const url=route("save"),snapshot=structuredClone(p),v=revision;
 writer=writer.catch(()=>{}).then(()=>request(url,snapshot)).then(()=>{if(v===revision)$("saveState").textContent="Сохранено на этом компьютере";});
 return writer;
}
function changed(){revision++;queueTimeline();$("saveState").textContent="Сохранение…";clearTimeout(timer);timer=setTimeout(()=>flush().catch(e=>{$("saveState").textContent="Не сохранено";message(e.message,true);}),350);}
function row(...nodes){const r=el("div",undefined,"row");r.append(...nodes.filter(Boolean));return r;}
function field(text,item,key,opt={}){
 const l=el("label",text), n=el(opt.options?"select":opt.multi?"textarea":"input");
 if(opt.options)for(const [value,name] of opt.options){const o=el("option",name);o.value=value;n.append(o);}
 if(opt.type)n.type=opt.type;
 for(const [k,v] of Object.entries(opt.attr||{}))n.setAttribute(k,v);
 if(opt.type==="checkbox")n.checked=Boolean(item[key]);else n.value=item[key]??"";
 n.oninput=()=>{item[key]=opt.type==="checkbox"?n.checked:opt.type==="number"?(n.value===""?null:n.valueAsNumber):n.value;changed();};
 if(opt.redraw)n.onchange=()=>opt.redraw();
 if(opt.type==="checkbox")l.prepend(n);else l.append(n);return l;
}
function selectAsset(text,item,key,kind,redraw){
 const options=[["","Не выбран"],...Object.keys(assets).filter(f=>kind.some(k=>match(f,k))).map(f=>[f,assets[f]])];
 return field(text,item,key,{options,redraw});
}
const n=(t,o,k,min,max,step=.01)=>field(t,o,k,{type:"number",attr:{min,max,step}});
const area=(t,o,k,max)=>field(t,o,k,{multi:true,attr:{maxlength:max}});
function details(title,...nodes){const e=el("details");e.append(el("summary",title),...nodes);return e;}
const newH3=()=>({prompt:"",mode:"text",refs:[],seconds:5,size:"544",quality:"fast4",ref_size:"match",seed:Math.floor(Math.random()*2**32)});
const newScene=()=>({id:id(),name:"Сцена "+(p.scenes.length+1),source:"",start:0,end:null,speed:1,layout:"fill",background:"",color:"#00ff00",db:0,bands:[],overlays:[],mute:false,h3:newH3()});
const newTrack=()=>({id:id(),name:"Аудио",file:"",start:0,offset:0,length:null,db:0,bands:[]});
function show(f,exportId){
 const url=exportId?media("export/"+exportId):media(f);
 const type=exportId?"video":match(f,"video")?"video":match(f,"audio")?"audio":"img";
 const target=el(type);target.src=url;
 if(type!=="img"){target.controls=true;target.preload="metadata";}else target.alt=assets[f]||"Предпросмотр";
 $("preview").replaceChildren(target);
 $("previewKind").textContent=exportId?"Собранный монтаж · смещения и обрезка учтены.":"Исходный файл · играет с начала, без монтажных смещений.";
 if(exportId){
  target.dataset.montage="1";target.addEventListener("loadedmetadata",()=>{if(headTime>0)target.currentTime=Math.min(headTime,target.duration);});
  target.ontimeupdate=()=>{headTime=target.currentTime;moveHead();};
 }
}
function blank(text){return el("p",text,"empty");}
function assetList(){
 $("assets").replaceChildren(...[...Object.entries(assets)].reverse().map(([f,name])=>{
 const d=el("div",undefined,"asset");
 const source=el("span",name+" ", "tl-source");
 if(match(f,"video")||match(f,"audio")){
  source.draggable=true;source.title="Перетащить на таймлайн";
  source.ondragstart=e=>{e.dataTransfer.effectAllowed="copy";e.dataTransfer.setData(ASSET_MIME,f);};
 }
 d.append(source,btn("Открыть исходник",()=>show(f)));
 if(match(f,"video"))d.append(btn("+ Сцена",()=>{const s=newScene();s.name=name.slice(0,100);s.source=f;p.scenes.push(s);changed();sceneList();}));
 if(match(f,"audio"))d.append(btn("+ Дорожка",()=>{const a=newTrack();a.name=name;a.file=f;a.db=name.startsWith("ACE-Step")?-16:0;p.tracks.push(a);changed();trackList();}));
 return d;}));
 const chips=Object.entries(assets).filter(([f])=>match(f,"video")||match(f,"audio")).reverse().map(([f,name])=>{
   const chip=el("button",(match(f,"video")?"▣ ":"♪ ")+name,"tl-source");
   chip.type="button";chip.draggable=true;chip.title="Перетащи на шкалу или нажми, чтобы добавить";
   chip.ondragstart=e=>{e.dataTransfer.effectAllowed="copy";e.dataTransfer.setData(ASSET_MIME,f);};
   chip.onclick=guard(()=>addAsset(f,match(f,"audio")?headTime:undefined));
   return chip;
 });
 $("timelineMedia").replaceChildren(...chips);
}
function bands(o,refresh){
 return details("Громкость по интервалам · секунды от начала этого клипа/дорожки",
 ...(o.bands??=[]).map((b,i)=>row(n("С",b,"start",0,180),n("До",b,"end",0,180),n("Поправка, дБ",b,"db",-60,24,.5),btn("Убрать",()=>{o.bands.splice(i,1);changed();refresh();}))),
 btn("+ Интервал",()=>{o.bands.push({start:0,end:1,db:-6});changed();refresh();}));
}
function overlays(s){
 return details("Плашки и изображения",
 ...s.overlays.map((o,i)=>el("div",undefined,"box")).map((d,i)=>{
  const o=s.overlays[i];d.append(selectAsset("Ассет",o,"file",["image"]),row(n("С, сек",o,"start",0,180),n("До конца, если пусто",o,"end",0,180),n("X, %",o,"x",0,100),n("Y, %",o,"y",0,100),n("Ширина, %",o,"width",5,100)),
   btn("Убрать плашку",()=>{s.overlays.splice(i,1);changed();sceneList();}));return d;}),
 btn("+ Плашка",()=>{s.overlays.push({file:"",start:0,end:null,x:50,y:88,width:64});changed();sceneList();}));
}
async function run(kind,settings,target){
 const current=p.id;
 await flush();
 if(!p||p.id!==current)throw Error("Проект изменился. Повтори команду в нужном проекте.");
 const r=await request("/api/shorts/"+current+"/run",{kind,settings,target});
 message("Задание принято. Можно закрыть вкладку, процесс продолжится.");
 await poll();
 return r;
}
function h3Form(s){
 const g=s.h3??=newH3();
 const ref=el("label","Референсы · порядок списка важен для первого/последнего кадра");
 const box=el("div");
 g.refs.forEach((f,i)=>{
  const slot={f};const selector=selectAsset("Изображение "+(i+1),slot,"f",["image"]);
  selector.querySelector("select").addEventListener("change",()=>{g.refs[i]=slot.f;changed();});
  box.append(row(selector,btn("Убрать",()=>{g.refs.splice(i,1);changed();sceneList();})));
 });
 ref.append(box);
 const supported=g.mode==="first"||g.mode==="first_last";
 return details("MiniMax H3 · параметры и генерация",
   area("Описание кадра (промпт)",g,"prompt",16000),
   row(field("Режим",g,"mode",{options:[["text","Текст → видео"],["ref","Референсы → видео"],["first","Первый кадр → видео"],["first_last","Первый + последний кадр"]],redraw:()=>{
    if(["first","first_last"].includes(g.mode))g.quality="high8";
    if(g.mode==="text")g.refs=[];changed();sceneList();}}),
   field("Качество",g,"quality",{options:supported?[["high8","8 шагов"]]:[["fast4","Черновик · 4 шага"],["high8","Качество · 8 шагов"]]}),
   field("Нативный размер",g,"size",{options:[["544","544 × 960"],["576","576 × 1024"],["704","704 × 1248"]]})),
   row(n("Секунды",g,"seconds",5,15,.1),n("Seed",g,"seed",0,4294967295,1),
    supported||g.mode==="text"?null:field("Размер референсов",g,"ref_size",{options:[["match","Под размер кадра"],["max","Максимум"]]})),
   g.mode==="text"?el("small","Референсы не нужны."):ref,
   g.mode!=="text"&&g.refs.length<9?btn("+ Изображение",()=>{g.refs.push("");changed();sceneList();}):el("span"),
   btn("Сгенерировать новый дубль",()=>run("h3",structuredClone(g),s.id),"primary"));
}
function sceneList(){
 const open={};
 for(const card of $("scenes").querySelectorAll("[data-scene]"))open[card.dataset.scene]=[...card.querySelectorAll("details")].map(x=>x.open);
 const bar=el("div",undefined,"bar");
 for(const [i,s] of p.scenes.entries()){const d=s.end===null||s.end===undefined?null:(s.end-s.start)/s.speed;bar.append(el("span",(i+1)+" · "+(d===null?"до конца":d.toFixed(1)+" с")));}
 $("scenes").replaceChildren(bar,...p.scenes.map((s,i)=>{
  s.color??="#00ff00";s.layout??="fill";s.background??="";s.mute??=false;s.db??=0;s.overlays??=[];const d=el("article",undefined,"box");d.dataset.scene=s.id;
  const move=j=>{if(j<0||j>=p.scenes.length)return;[p.scenes[i],p.scenes[j]]=[p.scenes[j],p.scenes[i]];changed();sceneList();};
  const copy=()=>{const c=structuredClone(s);c.id=id();c.name+=" · копия";p.scenes.splice(i+1,0,c);changed();sceneList();};
  d.append(row(el("h3","Сцена "+(i+1)),btn("↑",()=>move(i-1)),btn("↓",()=>move(i+1)),btn("Дублировать",copy),
   btn("Убрать",()=>{p.scenes.splice(i,1);changed();sceneList();})),
   row(field("Название",s,"name",{attr:{maxlength:100}}),selectAsset("Клип / моё видео",s,"source",["video"]),btn("Открыть исходник",()=>{if(s.source)show(s.source);})),
   row(n("Обрезка с, сек",s,"start",0,180),n("Обрезка до, сек (пусто = конец)",s,"end",0,180),n("Скорость ×",s,"speed",.5,2),
    n("Звук клипа, дБ",s,"db",-60,24,.5),field("Убрать звук",s,"mute",{type:"checkbox"})),
   row(field("Кадр и фон",s,"layout",{options:[["fill","Заполнить кадр"],["blur","Размытые поля"],["inset","Моё видео поверх фона"],["chroma","Заменить одноцветный фон"]],redraw:sceneList}),
    ["inset","chroma"].includes(s.layout)?selectAsset("Фон",s,"background",["video","image"]):null,
    s.layout==="chroma"?field("Цвет фона",s,"color",{type:"color"}):null),
   h3Form(s),overlays(s),bands(s,sceneList));
  [...d.querySelectorAll("details")].forEach((node,j)=>{node.open=open[s.id]?.[j]||false;});
  return d;}));
}
function trackList(){
 $("tracks").replaceChildren(...p.tracks.map((t,i)=>{
  const d=el("article",undefined,"box");d.append(row(field("Название",t,"name"),selectAsset("Аудиофайл",t,"file",["audio"]),
   btn("Убрать",()=>{p.tracks.splice(i,1);changed();trackList();})),
   row(n("Позиция на таймлайне, сек",t,"start",0,180),n("Срезать из исходника, сек",t,"offset",0,180),n("Длина, сек (необязательно)",t,"length",0,180),n("Громкость, дБ",t,"db",-60,24,.5)),bands(t,trackList));return d;}));
}
async function musicConnection(repair, target){
 target.textContent=repair?"Восстанавливаю подключение к RTX 4090…":"Проверяю подключение к RTX 4090…";
 try{
  const result=await request("/api/shorts/music-connection",{repair});
  target.textContent=result.message;message(result.message,result.state!=="ready");
 }catch(e){target.textContent="Не удалось проверить подключение.";throw e;}
}
function sound(){
 p.voiceDraft??={prompt:"",voice:"klenov_4.ogg",tempo:1,seed:42};
 p.musicDraft??={prompt:"",seconds:30,seed:42};
 p.sfxDraft??={prompt:"",seconds:5,seed:42};
 const blocks=[
  ["Drama 3 · речь",p.voiceDraft,"voice","Текст реплики, который будет прочитан",4000,
   row(voicePicker(p.voiceDraft),n("Темп ×",p.voiceDraft,"tempo",.75,1.5))],
  ["ACE-Step · музыка",p.musicDraft,"music","Описание инструментальной музыки",420,n("Длительность, сек",p.musicDraft,"seconds",5,180,.1)],
  ["MiniMax H3 · эффекты",p.sfxDraft,"sfx","Описание звукового эффекта (видеоряд не используется)",4000,n("Длительность, сек",p.sfxDraft,"seconds",5,15,.1)]];
 $("sound").replaceChildren(...blocks.map(([title,draft,kind,t,max,extra])=>{
  const d=el("div",undefined,"box");d.append(el("h3",title),area(t,draft,"prompt",max),extra,
  n("Seed",draft,"seed",0,4294967295,1),btn("Сгенерировать",()=>run(kind,structuredClone(draft)),"primary"));
  if(kind==="music"){
   const status=el("small","");status.id="musicConnectionStatus";status.setAttribute("role","status");
   d.append(row(btn("Проверить подключение",()=>musicConnection(false,status)),
                btn("Восстановить подключение",()=>musicConnection(true,status))),status);
  }
  return d;}));
}
const journalClock=new Intl.DateTimeFormat("ru-RU",{
  year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"
 });
 function jobDate(j){
  const finished=j.state==="done"||j.state==="error";
  const stamp=(finished?(j.finished_at??j.heartbeat):null)??j.created;
  if(!Number.isFinite(stamp)||stamp<=0)return el("small","Дата не сохранена","job-date");
  const date=new Date(stamp*1000);
  if(!Number.isFinite(date.valueOf()))return el("small","Дата не сохранена","job-date");
  const node=el("time",(j.state==="done"?"Готово: ":j.state==="error"?"Ошибка: ":"Запуск: ")+journalClock.format(date),"job-date");
  node.dateTime=date.toISOString();node.title=date.toLocaleString("ru-RU",{timeZoneName:"short"});
  return node;
 }
 function jobList(){
 const state={queued:"В очереди",running:"В работе",done:"Готово",error:"Ошибка",interrupted:"Прервано"};
 const kind={h3:"MiniMax",voice:"Drama 3",music:"ACE-Step",sfx:"Эффекты H3",export:"Экспорт"};
 $("jobs").replaceChildren(...jobs.slice(0,24).map(j=>{
  const d=el("div",undefined,"job");
  const preflightError=j.kind==="music"&&j.state==="error"&&/WinError 10061|очередь ComfyUI|ComfyUI queue|Ollama holds/.test(j.message||"");
  const description=preflightError&&/WinError 10061/.test(j.message||"")?
   "ComfyUI на RTX 4090 не отвечает. В блоке «Музыка» нажмите «Восстановить подключение», затем продолжите это задание.":j.message||"";
  d.append(el("strong",kind[j.kind]+" · "+state[j.state]),jobDate(j),el("p",description));
  if(j.result?.asset)d.append(btn("Открыть исходник",()=>show(j.result.asset)));
  const s=p.scenes.find(x=>x.id===j.target);
  if(j.kind==="h3"&&j.result?.asset&&s)d.append(btn("Выбрать этот дубль",()=>{s.source=j.result.asset;changed();sceneList();show(s.source);}));
  if(["voice","music","sfx"].includes(j.kind)&&j.result?.asset)d.append(btn("На таймлайн",()=>{const t=newTrack();t.name=kind[j.kind];t.file=j.result.asset;t.db=j.kind==="music"?-16:0;p.tracks.push(t);changed();trackList();}));
  if(["error","interrupted"].includes(j.state))d.append(btn("Продолжить это задание",async()=>{await request(route("resume"),{id:j.id});await poll();}));
  return d;}));
 $("exports").replaceChildren(...jobs.filter(j=>j.kind==="export"&&j.state==="done").slice(0,5).map(j=>{
  const d=el("div",undefined,"job"), a=el("a"," Скачать MP4");a.href=media("export/"+j.id);a.download="shorts-"+j.id.slice(0,8)+".mp4";
  d.append(el("p",j.result.width+" × "+j.result.height+" · "+j.result.seconds+" с"),jobDate(j),btn("Смотреть",()=>show("",j.id)),a);return d;}));
}
function editor(){
 $("editor").hidden=false;headTime=0;$("previewKind").textContent="Исходник или собранный монтаж.";$("preview").replaceChildren(blank("Выбери дубль в «Медиа» или собери ролик."));queueTimeline();
 $("telegram").hidden=!telegram;
 assetList();sceneList();sound();trackList();jobList();
 $("exportControls").replaceChildren(field("Разрешение",p,"resolution",{options:[["540","Черновик · 540 × 960"],["1080","Финал · 1080 × 1920"]]}),
  btn("Собрать MP4",()=>run("export",{resolution:p.resolution,scenes:structuredClone(p.scenes),tracks:structuredClone(p.tracks)}),"primary"));
}
async function poll(){
 if(!p||loading)return;
 const pid=p.id;const q=await request(route());
 if(p?.id!==pid)return;
 jobs=q.jobs;
 if(JSON.stringify(assets)!==JSON.stringify(q.assets)){assets=q.assets;assetList();sceneList();trackList();}
 jobList();maybeShowPreview();
}
async function open(pid){
 loading=true;
 try{
 if(p)await flush();
 if(!pid){p=null;$("editor").hidden=true;return;}
 const q=await request("/api/shorts/"+pid);
 p=q.project;assets=q.assets;jobs=q.jobs;revision++;selectedClip=null;lastTimelineEdit=null;
 localStorage.setItem("klevideo-shorts-active",pid);
 $("projects").value=pid;$("saveState").textContent="Открыт сохранённый проект";editor();
 }finally{loading=false;}
}
async function load(pid){
 const q=await request("/api/shorts");token=q.token;telegram=q.telegram;
 const sel=$("projects");sel.replaceChildren(el("option","Выбрать проект"));
 sel.options[0].value="";
 for(const item of q.projects){const opt=el("option",item.title);opt.value=item.id;sel.append(opt);}
 const prior=pid||localStorage.getItem("klevideo-shorts-active");
 if(q.projects.some(x=>x.id===prior))await open(prior);
}
$("projects").onchange=guard(()=>open($("projects").value));
$("newProject").onclick=guard(async()=>{const name=$("newName").value.trim();if(!name)throw Error("Введите название проекта");const a=await request("/api/shorts",{title:name});await load(a.id);$("newName").value="";});
$("addScene").onclick=()=>{p.scenes.push(newScene());changed();sceneList();};
$("addTrack").onclick=()=>{p.tracks.push(newTrack());changed();trackList();};
$("upload").onchange=guard(async()=>{
 const files=[...$("upload").files];const url=route("upload");
 try{for(const f of files){message("Импорт: "+f.name);await request(url,f,{raw:true,headers:{"X-File-Name":encodeURIComponent(f.name)}});}message("Медиа импортированы.");}
 finally{$("upload").value="";await poll();}
});
$("telegram").onclick=guard(async()=>{await request(route("telegram"),{});await poll();message("Плашка добавлена. Выбери её в настройках нужной сцены.");});
window.addEventListener("beforeunload",e=>{if($("saveState").textContent==="Сохранение…"){e.preventDefault();e.returnValue="";}});
setInterval(()=>poll().catch(()=>{}),3200);


/* Ordered video, absolute audio placement. No second copy of the project model. */
const ASSET_MIME="application/x-klevideo-asset";
const REORDER_MIME="application/x-klevideo-scene";
const durationCache=new Map();
let pxSecond=46,headTime=0,timelineFrame=0,activeDrag=false,durationPending=0;
const sec=v=>Number.isFinite(+v)?+v:0;
const stamp=t=>Math.max(0,t).toFixed(2)+" с";
function queueTimeline(){if(!timelineFrame)timelineFrame=requestAnimationFrame(()=>{timelineFrame=0;if(p&&!activeDrag)drawTimeline();});}
function adtsSeconds(bytes){
 let at=0,seconds=0,frames=0;
 if(bytes.length>=10&&bytes[0]===73&&bytes[1]===68&&bytes[2]===51)
  at=10+(bytes[6]&127)*2097152+(bytes[7]&127)*16384+(bytes[8]&127)*128+(bytes[9]&127);
 const rates=[96000,88200,64000,48000,44100,32000,24000,22050,16000,12000,11025,8000,7350];
 while(at+7<=bytes.length){
  if(bytes[at]!==255||(bytes[at+1]&246)!==240)return 0;
  const rate=rates[(bytes[at+2]>>2)&15],length=((bytes[at+3]&3)<<11)|(bytes[at+4]<<3)|(bytes[at+5]>>5);
  if(!rate||length<7||at+length>bytes.length)return 0;
  seconds+=1024*((bytes[at+6]&3)+1)/rate;frames++;at+=length;
 }
 return frames&&at===bytes.length?seconds:0;
}
async function audioLengthFallback(url){
 const probe=await fetch(url,{headers:{Range:"bytes=0-15"}});
 if(probe.status!==206)return 0;
 const total=Number((probe.headers.get("Content-Range")||"").split("/").pop());
 if(!Number.isSafeInteger(total)||total<7||total>24*1024*1024)return 0;
 const sample=new Uint8Array(await probe.arrayBuffer());
 if(sample[0]!==255&&!(sample[0]===73&&sample[1]===68&&sample[2]===51))return 0;
 const data=await fetch(url,{headers:{Range:"bytes=0-"+(total-1)}});
 if(data.status!==206)return 0;
 return adtsSeconds(new Uint8Array(await data.arrayBuffer()));
}
function probeLength(key){
 if(!key||!p)return;
 const url=media(key);
 if(durationCache.has(url)||durationPending>=6)return;
 durationCache.set(url,0);durationPending++;
 const e=el(match(key,"audio")?"audio":"video");e.preload="metadata";
 let done=false;
 const finish=async()=>{
  if(done)return;
  done=true;clearTimeout(timer);
  let length=e.duration;
  e.removeAttribute("src");e.load();
  if(!(Number.isFinite(length)&&length>0)&&match(key,"audio")){
   try{length=await audioLengthFallback(url);}catch{length=0;}
  }
  if(Number.isFinite(length)&&length>0)durationCache.set(url,length);
  durationPending--;queueTimeline();
 };
 const timer=setTimeout(finish,8000);
 e.onloadedmetadata=finish;e.onerror=finish;e.src=url;
}
function assetSeconds(key){return key?durationCache.get(media(key))||0:0;}
function sceneSeconds(s){
 const guessed=s.end??(assetSeconds(s.source)||s.h3?.seconds||5);
 return Math.max(.125,Math.round((guessed-sec(s.start))/Math.max(.5,sec(s.speed)||1)*24)/24);
}
function trackSeconds(t,videoEnd){
 const original=Math.max(0,assetSeconds(t.file)-sec(t.offset));
 return Math.max(.04,t.length??Math.min(original||3,Math.max(.04,videoEnd-sec(t.start))));
}
function updateCut(){changed();sceneList();trackList();queueTimeline();}
function addAsset(key,time,index){
 if(!Object.hasOwn(assets,key))return;
 if(match(key,"video")){
  if(p.scenes.length>=24)throw Error("В проекте максимум 24 сцены");
  const s=newScene();s.name=assets[key].slice(0,100);s.source=key;
  p.scenes.splice(index??p.scenes.length,0,s);
 }else if(match(key,"audio")){
  if(p.tracks.length>=16)throw Error("В проекте максимум 16 аудиодорожек");
  const t=newTrack();t.name=assets[key];t.file=key;
  t.start=time??0;t.db=t.name.startsWith("ACE-Step")?-16:0;p.tracks.push(t);
 }
 updateCut();
}
function previewMix(){
 const current=p.id;
 const settings={resolution:"540",scenes:structuredClone(p.scenes),tracks:structuredClone(p.tracks)};
 return run("export",settings).then(r=>{
  if(p?.id!==current)return;
  pendingPreview={project:current,job:r.job};
  message("Собираю черновой микс с текущими отступами и обрезкой.");
  maybeShowPreview();
 });
}
let pendingPreview=null;
function maybeShowPreview(){
 if(!pendingPreview||p?.id!==pendingPreview.project)return;
 const j=jobs.find(x=>x.id===pendingPreview.job);
 if(j?.state==="done"){pendingPreview=null;show("",j.id);message("Предпросмотр актуального монтажа готов.");}
 else if(j?.state==="error"){pendingPreview=null;message(j.message,true);}
}
function selectAt(time){
 headTime=Math.max(0,time);
 const v=$("preview").querySelector("video[data-montage]");
 if(v&&Number.isFinite(v.duration))v.currentTime=Math.min(headTime,v.duration);
 moveHead();
}
function moveHead(){
 const line=$("timeline").querySelector(".tl-head");
 if(line)line.style.left=(headTime*pxSecond)+"px";
 $("timeReadout").textContent=stamp(headTime);
}
function drawTimeline(){
 if(!p)return;
 for(const s of p.scenes)probeLength(s.source);
 for(const t of p.tracks)probeLength(t.file);
 let cur=0;
 const scenes=p.scenes.map(s=>{const a={s,at:cur,d:sceneSeconds(s)};cur+=a.d;return a;});
 const videoEnd=cur;
 const visibleTo=Math.max(20,Math.ceil(videoEnd+2),...p.tracks.map(t=>Math.ceil(sec(t.start)+trackSeconds(t,videoEnd)+1)));
 const viewport=$("timeline"); const scroll=viewport.scrollLeft;
 const content=el("div",undefined,"tl-content");content.style.width=(visibleTo*pxSecond)+"px";
 const ruler=el("div",undefined,"tl-ruler"), video=el("div",undefined,"tl-lane tl-video"),sound=el("div",undefined,"tl-sounds");
 const head=el("div",undefined,"tl-head");head.setAttribute("aria-hidden","true");
 const unit=pxSecond>=40?1:pxSecond>=26?2:5;
 function timeAt(x){return Math.min(180,Math.max(0,Math.round((x-content.getBoundingClientRect().left)/pxSecond*100)/100));}
 const dropIndex=(t,from="")=>scenes.filter(x=>x.s.id!==from&&t>=x.at+x.d/2).length;
 for(let i=0;i<=visibleTo;i+=unit){
  const tick=el("span",i+"с");tick.style.left=i*pxSecond+"px";ruler.append(tick);
 }
 ruler.setAttribute("aria-label","Шкала времени");ruler.onclick=e=>selectAt(timeAt(e.clientX));
 function place(el,at,d){
  el.style.left=(at*pxSecond)+"px";el.style.width=Math.max(6,d*pxSecond-2)+"px";return el;
 }
 video.setAttribute("aria-label","Видеоряд");
 if(!scenes.length)video.append(el("p","Перетащи сюда видео, чтобы добавить сцену.","tl-empty"));
 for(const {s,at,d} of scenes){
  const b=place(el("button",s.name||"Сцена","tl-clip"),at,d);b.type="button";b.draggable=true;
  b.title=(s.name||"Сцена")+" · "+stamp(at)+" → "+stamp(at+d);
  b.dataset.clip=s.id;b.dataset.kind="video";
  b.onclick=e=>pickClip("video",s.id,e.detail?timeAt(e.clientX):headTime>=at&&headTime<at+d?headTime:at);
  b.ondragstart=e=>{e.dataTransfer.effectAllowed="move";e.dataTransfer.setData(REORDER_MIME,s.id);};
  b.onkeydown=e=>{
   if(!e.altKey||!["ArrowLeft","ArrowRight"].includes(e.key))return;
   e.preventDefault();const i=p.scenes.indexOf(s),j=i+(e.key==="ArrowLeft"?-1:1);
   if(j>=0&&j<p.scenes.length){[p.scenes[i],p.scenes[j]]=[p.scenes[j],p.scenes[i]];updateCut();}
  };
  video.append(b);
 }
 const lanes=p.tracks.map(t=>{
  const lane=el("div",undefined,"tl-lane tl-audio");
  const b=place(el("button",t.name||"Аудио","tl-clip"),sec(t.start),trackSeconds(t,videoEnd));b.type="button";
  b.title=(t.name||"Аудио")+" · начало "+stamp(sec(t.start));b.dataset.track=t.id;b.dataset.clip=t.id;b.dataset.kind="audio";
  b.onclick=e=>{if(!e.detail)pickClip("audio",t.id,headTime);};
  b.onpointerdown=e=>{
   if(e.button!==0)return;
   const x=e.clientX,initial=sec(t.start);let next=initial,moved=false;
   pickClip("audio",t.id);
   b.setPointerCapture(e.pointerId);activeDrag=true;
   b.onpointermove=m=>{
    const dx=m.clientX-x;if(Math.abs(dx)>2)moved=true;if(!moved)return;
    next=Math.max(0,Math.min(179.95,Math.round((initial+dx/pxSecond)*100)/100));
    b.style.left=next*pxSecond+"px";$("timeReadout").textContent=stamp(next);b.classList.add("tl-moving");
   };
   const finish=cancel=>{
    b.onpointermove=null;b.onpointerup=null;b.onpointercancel=null;activeDrag=false;
    if(!cancel&&moved){t.start=next;updateCut();selectAt(next);}else {queueTimeline();if(!cancel)selectAt(timeAt(x));}
   };
   b.onpointerup=()=>finish(false);b.onpointercancel=()=>finish(true);
  };
  b.onkeydown=e=>{
   if(!["ArrowLeft","ArrowRight"].includes(e.key))return;
   e.preventDefault();const next=Math.max(0,Math.min(179.95,Math.round((sec(t.start)+(e.key==="ArrowLeft"?-1:1)*(e.shiftKey?1:.1))*100)/100));
   t.start=next;updateCut();selectAt(next);requestAnimationFrame(()=>$("timeline").querySelector('[data-track="'+CSS.escape(t.id)+'"]')?.focus());
  };
  lane.append(b);
  return lane;
 });
 const blankLane=el("div",undefined,"tl-lane tl-audio tl-drop");blankLane.append(el("p","Перетащи сюда аудио · позиция соответствует курсору.","tl-empty"));
 sound.setAttribute("aria-label","Звуковые дорожки");sound.append(...lanes,blankLane);
 content.append(ruler,video,sound,head);
 for(const lane of [video,sound]){
  lane.ondragover=e=>{
   const types=Array.from(e.dataTransfer.types);
   if(!types.some(t=>[ASSET_MIME,REORDER_MIME,"Files"].includes(t)))return;
   if(types.includes(REORDER_MIME)&&lane!==video)return;
   e.preventDefault();e.dataTransfer.dropEffect=types.includes(REORDER_MIME)?"move":"copy";lane.classList.add("tl-target");
  };
  lane.ondragleave=e=>{if(!lane.contains(e.relatedTarget))lane.classList.remove("tl-target");};
  lane.ondrop=guard(async e=>{
   e.preventDefault();lane.classList.remove("tl-target");
   const at=timeAt(e.clientX), moved=e.dataTransfer.getData(REORDER_MIME);
   if(moved&&lane===video){
    const i=p.scenes.findIndex(s=>s.id===moved);
    if(i>=0){const [s]=p.scenes.splice(i,1);p.scenes.splice(dropIndex(at,moved),0,s);updateCut();}
    return;
   }
   const key=e.dataTransfer.getData(ASSET_MIME),files=Array.from(e.dataTransfer.files),pid=p.id;
   let index=dropIndex(at),imported=0;
   if(key&&Object.hasOwn(assets,key)){addAsset(key,at,index);imported++;}
   for(const f of files){
    if(!match(f.name.toLowerCase(),"audio")&&!match(f.name.toLowerCase(),"video"))continue;
    if(p?.id!==pid)return;
    const item=await request("/api/shorts/"+pid+"/upload",f,{raw:true,headers:{"X-File-Name":encodeURIComponent(f.name)}});
    if(p?.id!==pid)return;
    assets[item.asset]=f.name;
    addAsset(item.asset,at,index);
    if(match(item.asset,"video"))index++;
    imported++;
   }
   if(files.length){assetList();await poll();}
   if(imported){selectAt(at);message("Добавлено на таймлайн.");}
   else message("Перетащи аудио или видео поддерживаемого формата.",true);
  });
 }
 viewport.replaceChildren(content);viewport.scrollLeft=scroll;moveHead();syncClipSelection();
}
$("timelineZoom").oninput=e=>{pxSecond=Number(e.target.value);queueTimeline();};
$("mixPreview").onclick=guard(async()=>{$("mixPreview").disabled=true;try{await previewMix();}finally{$("mixPreview").disabled=false;}});

let voiceInventory=null;
const knownVoices=[["klenov_4.ogg","Кленов · klenov_4.ogg"],["Klenov.m4a","Кленов · Klenov.m4a"]];
function voicePicker(draft){
 const root=el("div",undefined,"voice-picker");root.style.flex="2 1 180px";
 const slot=el("div"), note=el("small","Голоса из ComfyUI на 4090.");
 root.append(slot,note);
 function fill(list){
  const rows=new Map(knownVoices);
  for(const f of list)if(!rows.has(f))rows.set(f,f);
  if(draft.voice&&!rows.has(draft.voice))rows.set(draft.voice,draft.voice+" · сохранённый");
  slot.replaceChildren(field("Голос Drama 3",draft,"voice",{options:[...rows]}));
 }
 fill(voiceInventory?.files??[]);
 async function refresh(force=false){
  if(!force&&voiceInventory){fill(voiceInventory.files);if(voiceInventory.error)note.textContent="4090 недоступна. Показаны сохранённые варианты.";return;}
  note.textContent="Проверяю список голосов…";
  try{
   const v=await request("/api/voices");
   voiceInventory={files:v.files??[],error:v.error};
   if(root.isConnected){fill(voiceInventory.files);note.textContent=v.error?"4090 недоступна. Показаны сохранённые варианты.": "Голоса из ComfyUI на 4090.";}
  }catch{if(root.isConnected)note.textContent="Список на 4090 недоступен. Показаны сохранённые варианты.";}
 }
 root.append(btn("Обновить список",()=>refresh(true)));
 queueMicrotask(()=>refresh());
 return root;
}



let selectedClip=null,lastTimelineEdit=null;
function findClip(){
 if(!p||!selectedClip)return null;
 const list=selectedClip.kind==="video"?p.scenes:p.tracks;
 const index=list.findIndex(x=>x.id===selectedClip.id);
 return index>=0?{kind:selectedClip.kind,list,index,item:list[index]}:null;
}
function syncClipSelection(){
 const selected=findClip();
 $("tlSplit").disabled=!selected;
 $("tlDelete").disabled=!selected;
 $("tlUndo").disabled=!(lastTimelineEdit?.project===p?.id&&lastTimelineEdit?.revision===revision);
 $("clipSelected").textContent=selected?"Выбран: "+(selected.item.name||"фрагмент"):"Выбери фрагмент";
 for(const e of $("timeline").querySelectorAll("[data-clip]")){
  e.setAttribute("aria-pressed",String(Boolean(selected&&e.dataset.clip===selected.item.id&&e.dataset.kind===selected.kind)));
 }
}
function pickClip(kind,id,time){
 selectedClip={kind,id};syncClipSelection();
 if(Number.isFinite(time))selectAt(time);
}
function sceneSpan(s){
 const end=s.end??assetSeconds(s.source);
 if(!s.source||!(end>sec(s.start)))return null;
 const speed=Math.max(.5,sec(s.speed)||1);
 return {end,speed,frames:Math.round((end-sec(s.start))/speed*24)};
}
function clippedWindows(list,left,right,openEnds=false){
 return (list??[]).flatMap(x=>{
  const begin=Math.max(left,sec(x.start)),end=Math.min(right,x.end??right);
  if(end-begin<.010001)return [];
  return [{...x,start:Math.max(0,begin-left),end:openEnds&&x.end==null?null:end-left}];
 });
}
function commitTimelineEdit(before,description){
 updateCut();
 lastTimelineEdit={...before,revision};
 syncClipSelection();
 message(description);
}
function rememberTimeline(){
 return {project:p.id,scenes:structuredClone(p.scenes),tracks:structuredClone(p.tracks),selected:selectedClip};
}
function splitSelected(){
 const c=findClip();
 if(!c)throw Error("Сначала выбери фрагмент.");
 const {item,list,index,kind}=c;
 const max=kind==="video"?24:16;
 if(list.length>=max)throw Error("Достигнут лимит фрагментов: "+max+".");
 const before=rememberTimeline();
 const a=structuredClone(item),b=structuredClone(item);
 b.id=id();b.name=(item.name||"Фрагмент")+" · часть 2";
 if(kind==="video"){
  const info=sceneSpan(item);
  if(!info)throw Error("Выбери видео и дождись загрузки его длительности.");
  const at=list.slice(0,index).reduce((sum,s)=>sum+sceneSeconds(s),0);
  const frames=Math.round((headTime-at)*24);
  if(frames<3||info.frames-frames<3)throw Error("Поставь указатель внутри клипа, минимум в трёх кадрах от края.");
  const local=frames/24,length=info.frames/24,cut=sec(item.start)+local*info.speed;
  a.end=cut;b.start=cut;
  for(const [part,left,right] of [[a,0,local],[b,local,length]]){
   part.bands=clippedWindows(item.bands,left,right);
   part.overlays=clippedWindows(item.overlays,left,right,true);
  }
  if(item.background&&match(item.background,"video")&&["inset","chroma"].includes(item.layout))
   b.backgroundOffset=(Number(item.backgroundOffset)||0)+local;
  headTime=at+local;
 }else{
  const span=assetSeconds(item.file);
  if(!item.file||(!span&&item.length==null))throw Error("Выбери аудио и дождись загрузки его длительности.");
  const videoEnd=p.scenes.reduce((sum,s)=>sum+sceneSeconds(s),0);
  const at=sec(item.start),offset=sec(item.offset);
  const len=Math.min(item.length??Math.max(0,span-offset),Math.max(0,videoEnd-at),span?Math.max(0,span-offset):Infinity);
  const local=Math.round((headTime-at)*48000)/48000;
  if(local<.03||len-local<.03)throw Error("Поставь указатель внутри дорожки, минимум в 0,03 с от края.");
  a.length=local;b.start=at+local;b.offset=offset+local;b.length=len-local;
  a.bands=clippedWindows(item.bands,0,local);
  b.bands=clippedWindows(item.bands,local,len);
  headTime=b.start;
 }
 list.splice(index,1,a,b);selectedClip={kind,id:b.id};
 commitTimelineEdit(before,"Фрагмент разрезан.");
}
function deleteSelected(){
 const c=findClip();
 if(!c)return;
 const before=rememberTimeline();
 c.list.splice(c.index,1);selectedClip=null;
 commitTimelineEdit(before,c.kind==="video"?"Видео убрано из монтажа. Следующие сцены сдвинулись; позиции аудио не менялись.":"Аудиофрагмент убран из монтажа.");
}
function undoTimelineEdit(){
 if(!lastTimelineEdit||lastTimelineEdit.project!==p?.id||lastTimelineEdit.revision!==revision)return;
 const snap=lastTimelineEdit;lastTimelineEdit=null;
 p.scenes=snap.scenes;p.tracks=snap.tracks;selectedClip=snap.selected;
 updateCut();syncClipSelection();message("Последнее действие на таймлайне отменено.");
}
$("tlSplit").onclick=guard(splitSelected);
$("tlDelete").onclick=guard(deleteSelected);
$("tlUndo").onclick=guard(undoTimelineEdit);
$("montage").onkeydown=guard(e=>{
 if(e.target.closest("input,select,textarea,[contenteditable]"))return;
 if(e.key==="Delete"&&findClip()){e.preventDefault();deleteSelected();}
 if(e.code==="KeyS"&&!e.ctrlKey&&!e.metaKey&&!e.altKey&&findClip()){e.preventDefault();splitSelected();}
 if(e.code==="KeyZ"&&(e.ctrlKey||e.metaKey)&&!$("tlUndo").disabled){e.preventDefault();undoTimelineEdit();}
});

guard(()=>load())();
