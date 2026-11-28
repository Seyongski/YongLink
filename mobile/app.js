"use strict";
const $=id=>document.getElementById(id);
let key="",timer=null,busy=false,models=[],epoch=0,job=null;
function message(text){$("message").textContent=text;}
async function call(path,body){
  const current=epoch;
  const r=await fetch(path,{method:body?"POST":"GET",headers:{Authorization:"Bearer "+key,...(body?{"Content-Type":"application/json"}:{})},body:body?JSON.stringify(body):undefined,cache:"no-store",credentials:"omit",redirect:"error",signal:AbortSignal.timeout(10000)});
  if(current!==epoch)throw Error("disconnected");
  if(r.status===401){disconnect();throw Error("접속 키가 만료되었거나 잘못되었습니다.");}
  if(!r.ok)throw Error("PC 요청 실패 ("+r.status+")");
  return r.json();
}
function disconnect(){epoch++;key="";clearTimeout(timer);timer=null;models=[];job=null;$("key").value="";$("providers").replaceChildren();$("model").replaceChildren();delete $("model").dataset.sig;$("prompt").value="";$("output").textContent="";$("jobState").textContent="작업 없음";$("usage").textContent="";$("workspace").hidden=true;$("login").hidden=false;$("connection").textContent="미연결";}
function render(s){
  $("pcState").textContent=s.busy?"PC 작업 중":"PC 준비";
  const selected=$("model").value;
  models=s.models||[];
  const opts=models.map((x,i)=>{const o=document.createElement("option");o.value=String(i);o.textContent=x.label;return o;});
  const currentSig=JSON.stringify(models);if($("model").dataset.sig!==currentSig){$("model").replaceChildren(...opts);$("model").dataset.sig=currentSig;}
  if(opts.length&&Number(selected)<opts.length)$("model").value=selected;
  $("providers").replaceChildren(...(s.quotas||[]).map(q=>{const d=document.createElement("div");d.className="provider";d.textContent=q.label+" · "+q.summary;return d;}));
  const j=job=s.job;
  $("cancelJob").disabled=!j||!["pending","running"].includes(j.state);
  $("jobState").textContent=j?j.state+" · "+j.provider:"작업 없음";
  $("output").textContent=j?.output||"";
  $("usage").textContent=j?.tokens!=null?"공식 총 토큰: "+j.tokens:"";
  $("send").disabled=busy||s.busy||!models.length||["pending","running"].includes(j?.state);
}
async function poll(){
  if(!key)return;const current=epoch;
  try{const s=await call("/api/status");if(epoch!==current)return;render(s);$("connection").textContent="연결됨";$("login").hidden=true;$("workspace").hidden=false;message("");}
  catch(e){if(epoch===current)message(e.message);}
  if(key&&epoch===current)timer=setTimeout(poll,2000);
}
$("connect").onclick=()=>{const v=$("key").value.trim();if(!/^[0-9a-fA-F]{64}$/.test(v)){message("64자리 접속 키를 확인하세요.");return;}disconnect();key=v;poll();};
$("disconnect").onclick=disconnect;
$("send").onclick=async()=>{if(busy||!key)return;const m=models[Number($("model").value)],prompt=$("prompt").value.trim();if(!m||!prompt)return;busy=true;$("send").disabled=true;try{await call("/api/request",{provider:m.provider,model:m.model,prompt});$("prompt").value="";message("PC 승인 대기 중");}catch(e){message(e.message);}finally{busy=false;}};
$("cancelJob").onclick=async()=>{if(!job||!confirm("현재 모바일 요청을 취소할까요? 이미 사용한 토큰은 복구되지 않습니다."))return;try{await call("/api/cancel",{provider:"cancel",model:"",prompt:job.id});message("취소 요청 전달");}catch(e){message(e.message);}};
window.addEventListener("pagehide",disconnect);
