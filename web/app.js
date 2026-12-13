const $ = id => document.getElementById(id);
let avatarReferences = [];
function renderAvatarReferences(message = "") {
  const list = $("avatar-reference-list");
  $("avatar-reference-count").textContent =
    `Дополнительные изображения: ${avatarReferences.length} из 8${message}`;
  list.replaceChildren(...avatarReferences.map(file => {
    const item = document.createElement("li");
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Убрать";
    remove.setAttribute("aria-label", `Убрать ${file.name}`);
    remove.onclick = () => {
      avatarReferences = avatarReferences.filter(reference => reference !== file);
      renderAvatarReferences();
    };
    item.append(file.name + " ", remove);
    return item;
  }));
  list.hidden = avatarReferences.length === 0;
}
$("avatar-draft").elements.references.onchange = event => {
  const input = event.currentTarget;
  const combined = [...avatarReferences];
  for (const file of input.files) {
    if (!combined.some(other => other.name === file.name && other.size === file.size &&
        other.lastModified === file.lastModified)) combined.push(file);
  }
  input.value = "";
  if (combined.length > 8) {
    renderAvatarReferences(". Слишком много файлов в последнем выборе.");
    return;
  }
  avatarReferences = combined;
  renderAvatarReferences();
};
$("avatar-draft").onsubmit = async event => {
  event.preventDefault();
  const fields = new FormData(event.currentTarget);
  const [width, height] = fields.get("size").split("x").map(Number);
  const images = [fields.get("portrait"), ...avatarReferences];
  const audio = fields.get("audio");
  const status = $("avatar-status");
  if(images.length > 9) {
    status.textContent = "Можно выбрать до 9 изображений вместе с портретом.";
    return;
  }
  const draft = {
    model: "MiniMax H3 REF2VA", prompt: fields.get("prompt").trim(),
    images: images.map(file => file.name),
    seconds: Number(fields.get("seconds")), width, height,
    quality: fields.get("quality"), ref_size: fields.get("ref_size"),
    seed: fields.get("seed") === "" ? null : Number(fields.get("seed")),
    voice: "klenov_4", speech: fields.get("speech").trim(),
    audio: audio.name || null
  };
  if(event.submitter?.id !== "avatar-save") {
    const button = $("avatar-launch");
    const id = crypto.randomUUID().replaceAll("-", "");
    if(draft.speech && !audio.name) {
      status.textContent = "Загрузите готовую озвучку Drama 3 для введённой реплики.";
      return;
    }
    if(images.reduce((size, file) => size + file.size, audio.size) > 70 * 1024 * 1024) {
      status.textContent = "Общий размер файлов должен быть до 70 МБ.";
      return;
    }
    button.disabled = true;
    $("avatar-download").hidden = true;
    status.textContent = "Загружаю файлы в ComfyUI…";
    try {
      const attachment = async file => ({name:file.name, data:await encode(file)});
      const response = await fetch("/api/avatar", {method:"POST",
        headers:{"Content-Type":"application/json","X-Studio-Token":token || ""},
        body: JSON.stringify({...draft, id, images:await Promise.all(images.map(attachment)),
          audio:audio.name ? await attachment(audio) : null})});
      const result = await response.json();
      if(!response.ok) throw Error(result.error);
      localStorage.setItem("avatar-job", id);
      await watchAvatar(id);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
    return;
  }
  const url = URL.createObjectURL(new Blob([JSON.stringify(draft, null, 2)], {type:"application/json"}));
  const link = document.createElement("a");
  link.href = url;
  link.download = "klevideo-avatar-draft.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  $("avatar-status").textContent = "Черновик скачан. В нём настройки и имена файлов.";
};
async function watchAvatar(id) {
  const response = await fetch(`/api/avatar/${id}`, {cache:"no-store"});
  const result = await response.json();
  if(!response.ok) throw Error(result.error);
  $("avatar-status").textContent = result.ready ? "Аватар готов." : "Аватар в очереди или рендерится в ComfyUI.";
  if(result.ready) {
    $("avatar-download").href = `/media/avatar/${id}/avatar.mp4`;
    $("avatar-download").hidden = false;
    return;
  }
  setTimeout(() => {
    if(localStorage.getItem("avatar-job") === id) resumeAvatar(id);
  }, 8000);
}
function resumeAvatar(id) {
  watchAvatar(id).catch(error => {$("avatar-status").textContent = error.message;});
}
const avatarJob = localStorage.getItem("avatar-job");
if(avatarJob) resumeAvatar(avatarJob);
function addAvatarScene() {
  const container = $("avatar-scenes");
  if(container.children.length >= 12) return;
  const row = document.createElement("fieldset");
  row.innerHTML = '<label>Описание сцены<textarea name="prompt" rows="3" required maxlength="16000"></textarea></label>' +
    '<label>Реплика<textarea name="speech" rows="2" required maxlength="1000"></textarea></label>' +
    '<div class="grid"><label>Длительность, с<input name="seconds" type="number" min="5" max="15" step="0.1" value="9" required></label>' +
    '<label>Темп речи<input name="tempo" type="number" min="1" max="1.5" step="0.01" value="1.12" required></label></div>' +
    '<label><span><input name="show_avatar" type="checkbox" checked> Ведущий в кадре</span></label>' +
    '<button type="button">Убрать сцену</button>';
  row.querySelector("button").onclick = () => {if(container.children.length > 1) row.remove();};
  container.append(row);
}
$("avatar-add-scene").onclick = addAvatarScene;
addAvatarScene();
async function watchAvatarBatch(id) {
  const state = $("avatar-batch-state");
  try {
    const response = await fetch(`/api/avatar-batch/${id}`, {cache:"no-store"});
    const result = await response.json();
    if(!response.ok) throw Error(result.error);
    if(result.status === "completed") {
      state.textContent = "Ролик готов.";
      $("avatar-batch-download").href = `/media/avatar-batch/${id}/final.mp4`;
      $("avatar-batch-download").hidden = false;
    } else if(result.status === "blocked") {
      state.textContent = result.reason;
    } else {
      state.textContent = `В очереди: реплик ${Object.keys(result.speech || {}).length}, сцен MiniMax ${Object.keys(result.video || {}).length}.`;
      setTimeout(() => {
        if(localStorage.getItem("avatar-batch") === id) watchAvatarBatch(id);
      }, 8000);
    }
  } catch(error) {state.textContent = error.message;}
}
$("avatar-batch").onsubmit = async event => {
  event.preventDefault();
  const form = $("avatar-draft").elements;
  const state = $("avatar-batch-state");
  const button = $("avatar-batch-launch");
  const portrait = form.portrait.files[0];
  if(!portrait) {state.textContent = "Выберите портрет выше."; return;}
  button.disabled = true;
  $("avatar-batch-download").hidden = true;
  state.textContent = "Отправляю сцены…";
  try {
    const [width, height] = form.size.value.split("x").map(Number);
    const shots = [...$("avatar-scenes").children].map(row =>
      Object.fromEntries([...row.querySelectorAll("textarea, input")].map(input =>
        [input.name, input.type === "checkbox" ? input.checked : input.value])));
    const images = await Promise.all([portrait, ...avatarReferences].map(async file =>
      ({name:file.name, data:await encode(file)})));
    const response = await fetch("/api/avatar-batch", {method:"POST",
      headers:{"Content-Type":"application/json","X-Studio-Token":token || ""},
      body:JSON.stringify({width, height, quality:form.quality.value, ref_size:form.ref_size.value,
        seed:form.seed.value === "" ? null : Number(form.seed.value), shots, images})});
    const result = await response.json();
    if(!response.ok) throw Error(result.error);
    localStorage.setItem("avatar-batch", result.id);
    await watchAvatarBatch(result.id);
  } catch(error) {state.textContent = error.message;}
  finally {button.disabled = false;}
};
const batchJob = localStorage.getItem("avatar-batch");
if(batchJob) watchAvatarBatch(batchJob);
$("avatar-check").onclick = async () => {
  const button = $("avatar-check");
  const status = $("avatar-status");
  button.disabled = true;
  status.textContent = "Проверяю ноды на RTX 4090…";
  try {
    const response = await fetch("/api/avatar/comfy", {cache:"no-store", signal:AbortSignal.timeout(25000)});
    const result = await response.json();
    if (!response.ok) throw Error(result.error);
    status.textContent = result.missing.length
      ? "ComfyUI доступен. Отсутствуют ноды: " + result.missing.join(", ")
      : "ComfyUI доступен. Ноды для аватара и аудио найдены.";
  } catch (error) {
    status.textContent = error.message || "Проверка ComfyUI не удалась.";
  } finally {
    button.disabled = false;
  }
};
const names = {completed:"Готово",blocked:"Пауза",running:"В работе",planning:"Подготовка",planned:"Запланирован",paused:"Приостановлен",queued:"В очереди"};
let token, selected, sending=false, playing;
const title = run => (run.idea || run.id).split(/[\n]/)[0].slice(0,100);
function render(data) {
  token=data.token;
  $("connection").textContent=data.busy?"Конвейер работает":"Сервер доступен";
  $("launch").disabled=data.busy || sending;
  selected ||= data.runs[0]?.id;
  $("runs").replaceChildren(...data.runs.map(run=>{
    const row=document.createElement("button");
    row.className="run-row"; row.type="button"; row.setAttribute("aria-pressed",String(selected===run.id));
    const label=document.createElement("strong"); label.textContent=title(run);
    const state=document.createElement("span"); state.textContent=names[run.state.status]||run.state.status;
    row.append(label,state); row.onclick=()=>{selected=run.id;render(data);$("run-title").focus();};
    return row;
  }));
  if (!data.runs.length) $("runs").textContent="Запусков пока нет.";
  const run=data.runs.find(r=>r.id===selected);
  $("run").hidden=!run;
  if(!run) return;
  $("run-title").textContent=title(run);
  $("run-title").tabIndex=-1;
  $("run-state").textContent=names[run.state.status]||run.state.status;
  const stage=[run.state.message,run.state.reason].filter(Boolean);
  if(Number.isInteger(run.state.done) && run.state.total>0) stage.push(`Обработано ${run.state.done} из ${run.state.total} (${run.state.percent}%)`);
  if(run.state.unavailable) stage.push(`Проверка недоступна для сцен: ${run.state.unavailable}`);
  if(run.result?.duration) stage.push(`${run.result.duration} с · ${run.result.frames} кадров`);
  $("stage").textContent=stage.join("\n");
  $("progress").hidden=typeof run.state.percent!=="number" || run.state.status==="completed";
  if(!$("progress").hidden) $("progress").value=run.state.percent;
  $("run-idea").textContent=run.idea;
  $("video").hidden=$("download").hidden=!run.video;
  const url=run.video?`/media/${encodeURIComponent(run.id)}/video.mp4`:"";
  if(playing!==url){playing=url;if(url){$("video").src=url;$("download").href=url;}else{$("video").removeAttribute("src");$("video").load();}}
  $("warnings").textContent=run.result?.remaining_warnings?.length?"Замечания к сценам: "+run.result.remaining_warnings.join(", "):"";
  $("resume").hidden=!(run.resumable && !data.busy);
  const qa=$("resume").elements.cloud_qa_limit;
  $("limit-label").hidden=run.qa_backend!=="codex";
  qa.disabled=$("limit-label").hidden;
  qa.min=run.cloud_qa_limit||1;
  if(qa.dataset.run!==run.id){qa.value=run.cloud_qa_limit||"";qa.dataset.run=run.id;}
}
let refreshing=false;
async function refresh() {
  if(refreshing)return;
  refreshing=true;
  $("refresh-status").disabled=true;
  try {const response=await fetch("/api/runs",{cache:"no-store",signal:AbortSignal.timeout(5000)}); if(!response.ok)throw Error();render(await response.json());}
  catch {$("connection").textContent="Нет связи с сервисом";}
  finally {refreshing=false;$("refresh-status").disabled=false;}
}
async function send(url,data) {
  if(sending) return;
  sending=true;$("launch").disabled=true;$("notice").textContent="Отправляю…";
  try{
    const response=await fetch(url,{method:"POST",headers:{"Content-Type":"application/json","X-Studio-Token":token||""},body:JSON.stringify(data)});
    const result=await response.json();if(!response.ok)throw Error(result.error);
    selected=result.id;$("notice").textContent="Прогон запущен.";
  }catch(error){$("notice").textContent=error.message;}finally{sending=false;await refresh();}
}
const encode = file => new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(",")[1]);reader.onerror=()=>reject(Error("Не удалось прочитать файл"));reader.readAsDataURL(file);});
$("create").onsubmit=async event=>{
  event.preventDefault();
  const fields=Object.fromEntries(new FormData(event.currentTarget));
  for(const key of ["style","audience","purpose"]) fields[key]=fields[key].trim()||"auto";
  fields.voice_reference=fields.voice_reference.trim();
  if(fields.voice.startsWith("file:")){
    fields.voice_reference ||= fields.voice.slice(5);
    fields.voice="klenov";
  }
  fields.cloud_qa_limit=Number(fields.cloud_qa_limit);
  fields.imagegen_limit=Number(fields.imagegen_limit);
  const files=[...$("uploads").files];
  if(files.length>4||files.reduce((sum,file)=>sum+file.size,0)>16*1024*1024){$("notice").textContent="Допустимо до четырёх файлов общим размером до 16 МБ.";return;}
  try{fields.uploads=await Promise.all(files.map(encode));await send("/api/runs",fields);}catch(error){$("notice").textContent=error.message;}
};
$("resume").onsubmit=event=>{
  event.preventDefault();
  const input=event.currentTarget.elements.cloud_qa_limit;
  const data=!input.disabled && input.value && Number(input.value)>Number(input.min)?{cloud_qa_limit:Number(input.value)}:{};
  send(`/api/runs/${encodeURIComponent(selected)}/resume`,data);
};
async function loadVoices(){
  const button=$("reload-voices"), message=$("voice-message");
  button.disabled=true; message.textContent="Загружаю список…";
  try{
    const response=await fetch("/api/voices",{cache:"no-store"});
    if(!response.ok) throw Error();
    const data=await response.json(), selector=$("voices"), previous=selector.value;
    const presets=data.presets.map(preset=>new Option(preset.id === "klenov" ? "Klenov · русский" : preset.id,preset.id));
    selector.replaceChildren(...presets,new Option("Авто","auto"),...data.files.map(file=>new Option(file,"file:"+file)));
    if([...selector.options].some(option=>option.value===previous)) selector.value=previous;
    $("voice-files").replaceChildren(...data.files.map(file=>new Option(file,file)));
    $("voice-folder").textContent=data.folder;
    message.textContent=data.error || (data.files.length?"":"В папке пока нет подходящих аудиофайлов.");
  }catch{message.textContent="Список недоступен. Можно ввести имя файла вручную.";}
  finally{button.disabled=false;}
}
$("reload-voices").onclick=loadVoices;
function showResolution(){
  const {aspect,resolution}=$("create").elements;
  const sizes={standard:{"16:9":"768×432","9:16":"432×768","1:1":"576×576"},
    720:{"16:9":"1280×720","9:16":"720×1280","1:1":"720×720"},
    1080:{"16:9":"1920×1080","9:16":"1080×1920","1:1":"1080×1080"}};
  $("resolution-preview").textContent=`Итоговый размер ${sizes[resolution.value][aspect.value]}`;
}
$("create").elements.aspect.onchange=showResolution;
$("create").elements.resolution.onchange=showResolution;
showResolution();
$("refresh-status").onclick=refresh;
refresh();loadVoices();setInterval(refresh,3000);
