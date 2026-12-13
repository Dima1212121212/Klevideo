"use strict";
const assert=require("node:assert/strict"),vm=require("node:vm"),fs=require("node:fs");
class Element{
 constructor(){this.style={};this.children=[];this.classList={add(){},remove(){}};this.dataset={};}
 append(...nodes){this.children.push(...nodes);}
 replaceChildren(...nodes){this.children=nodes;}
 setAttribute(){}
 setPointerCapture(){}
 querySelector(){return null;}
 querySelectorAll(){return [];}
 getBoundingClientRect(){return {left:0};}
}
const elements={};
const ctx=vm.createContext({console,structuredClone,crypto:require("node:crypto").webcrypto,
 document:{getElementById:k=>elements[k]??=new Element(),createElement:()=>new Element()},
 window:{addEventListener(){}},setInterval(){},requestAnimationFrame(){return 1;}});
vm.runInContext(fs.readFileSync("web/shorts.js","utf8").replace("guard(()=>load())();",""),ctx);
const cases=String.raw`
 p={id:"fixture",scenes:[],tracks:[]};
 assets={"a.mp4":"A","b.mp4":"B","line.m4a":"Реплика"};
 durationCache.set(media("a.mp4"),12);durationCache.set(media("b.mp4"),8);durationCache.set(media("line.m4a"),6);
 let saved=0;changed=()=>saved++;sceneList=()=>{};trackList=()=>{};queueTimeline=()=>{};
 const rendering=()=>{drawTimeline();return $("timeline").children[0].children;};
 const transfer=(entries,files=[])=>({types:Object.keys(entries), files, getData:k=>entries[k]||""});
 const drop=(dataTransfer,clientX)=>({dataTransfer,clientX,preventDefault(){}});
 (async()=>{
  let [_,video,sound]=rendering();
  await video.ondrop(drop(transfer({[ASSET_MIME]:"a.mp4"}),0));
  [_,video,sound]=rendering();
  await video.ondrop(drop(transfer({[ASSET_MIME]:"b.mp4"}),12*46));
  [_,video,sound]=rendering();
  await sound.ondrop(drop(transfer({[ASSET_MIME]:"line.m4a"}),15*46));
  if(p.scenes.map(s=>s.source).join()!=="a.mp4,b.mp4"||p.tracks[0].start!==15)throw Error("Insert failed");
  [_,video,sound]=rendering();
  const b=sound.children[0].children[0];
  b.onpointerdown({button:0,pointerId:1,clientX:15*46});b.onpointermove({clientX:16.25*46});b.onpointerup();
  if(p.tracks[0].start!==16.25)throw Error("Unexpected drag position");
  [_,video,sound]=rendering();
  await video.ondrop(drop(transfer({[REORDER_MIME]:p.scenes[1].id}),5));
  if(p.scenes[0].source!=="b.mp4"||saved!==5)throw Error("Order/save mismatch");
  request=async (url,file,opt)=>{if(!url.endsWith("/upload")||!opt.raw)throw Error("Expected upload");return {asset:"import.mp3"};};
  poll=async()=>{};assetList=()=>{};message=()=>{};selectAt=()=>{};
  [_,video,sound]=rendering();
  await sound.ondrop(drop(transfer({},[{name:"External.MP3"}]),4.5*46));
  if(p.tracks[1].file!=="import.mp3"||p.tracks[1].start!==4.5||saved!==6)throw Error("External drop did not update project");
  const s=p.scenes[0];
  Object.assign(s,{start:1,end:7,speed:1.5,layout:"inset",background:"a.mp4",bands:[{start:1,end:3,db:-6}],overlays:[{file:"badge.png",start:1.5,end:null}]});
  pickClip("video",s.id);headTime=2;splitSelected();
  if(p.scenes.length!==3||p.scenes[0].end!==4||p.scenes[1].start!==4||p.scenes[1].backgroundOffset!==2)throw Error("Video split: source trim or background offset");
  if(p.scenes[0].overlays[0].start!==1.5||p.scenes[1].overlays[0].start!==0||p.scenes[1].bands[0].end!==1)throw Error("Video split: overlays or gain");
  if(p.tracks[0].start!==16.25)throw Error("Video split shifted audio");
  deleteSelected();if(p.scenes.length!==2||p.scenes[0].end!==4)throw Error("Video delete");
  undoTimelineEdit();if(p.scenes.length!==3)throw Error("Video undo");
  const a=p.tracks[0];a.start=8;a.offset=.37;a.length=4;a.bands=[{start:.5,end:2.5,db:3}];
  pickClip("audio",a.id);headTime=9.5;splitSelected();
  const [left,right]=p.tracks;
  if(left.length!==1.5||right.start!==9.5||right.offset!==1.87||right.length!==2.5||right.bands[0].end!==1)throw Error("Audio split: source / timeline / gain");
  deleteSelected();if(p.tracks.length!==2||p.tracks[0].file!=="line.m4a")throw Error("Audio delete");
  undoTimelineEdit();if(p.tracks.length!==3)throw Error("Audio undo");
  headTime=right.start;
  try{splitSelected();throw Error("Edge cut accepted");}catch(e){if(!e.message.includes("указатель"))throw e;}
 })();
`;
(async()=>{await vm.runInContext(cases,ctx);assert.ok(true);console.log("Timeline: insert at 15 s, drag to 16.25 s, reorder, split, delete, undo, autosave hooks OK");})().catch(e=>{console.error(e);process.exitCode=1;});