"use strict";
(() => {
  const el = id => document.getElementById(id);
  const token = location.hash.slice(1) || sessionStorage.getItem("dc-studio-session");
  if (location.hash) {
    sessionStorage.setItem("dc-studio-session", token);
    history.replaceState(null, "", location.pathname);
  }
  const number = (v, digits = 2) => v.toLocaleString("en-GB", {maximumFractionDigits: digits});
  const euro = v => new Intl.NumberFormat("en-IE", {style:"currency",currency:"EUR",maximumFractionDigits:0}).format(v);
  const form = el("inputs");
  let catalog, result, baseline, dirty = false, busy = false, saveKey = null;
  let seriesRequest = 0, baselineRequest = 0;
  function msg(text, error = false) {
    el("message").textContent = text;
    el("message").classList.toggle("error", error);
  }
  function actions() {
    el("run").disabled = !catalog || busy;
    el("save").disabled = dirty || !result || busy || saveKey === "saved";
    el("export").disabled = dirty || !result || busy;
  }
  async function api(path, data) {
    const options = {headers: {"X-Studio-Session": token || ""}, cache: "no-store"};
    if (data !== undefined) {
      options.method = "POST"; options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(data);
    }
    const response = await fetch(path, options);
    const item = await response.json();
    if (!response.ok) throw Error(item.error || "The simulator could not complete the request.");
    return item;
  }
  function line(label, value) {
    const row = document.createElement("div"), name = document.createElement("span"), n = document.createElement("strong");
    row.className = "line"; name.textContent = label; n.textContent = value; row.append(name, n); return row;
  }
  function putOptions(select, entries) {
    select.replaceChildren(...entries.map(([key, title]) => new Option(title, key)));
  }
  function fill(inputs) {
    for (const [k,v] of Object.entries(inputs)) el(k).value = String(v);
  }
  function read() {
    const values = {};
    for (const key of Object.keys(catalog.presets.inference))
      values[key] = key in catalog.limits ? el(key).valueAsNumber : el(key).value;
    return values;
  }
  function edit() {
    ++seriesRequest; busy = false; dirty = true; saveKey = null;
    el("preset").value = "";
    msg("Inputs changed. Run again to update the displayed results."); actions();
  }
  function draw() {
    if (!result) return;
    const canvas = el("chart"), w = canvas.clientWidth, h = canvas.clientHeight;
    if (w < 70 || h < 70) return;
    const ratio = Math.min(window.devicePixelRatio || 1, 3);
    canvas.width = Math.round(w * ratio); canvas.height = Math.round(h * ratio);
    const ctx = canvas.getContext("2d"); ctx.scale(ratio, ratio);
    const left = 44, right = w - 12, top = 17, bottom = h - 24;
    const rows = result.hours;
    const peak = Math.max(...rows.map(r => Math.max(r.facility_kw,r.generation_kw,r.grid_import_kw))) / 1000;
    const base = 10 ** Math.floor(Math.log10(Math.max(peak / 4,1e-8)));
    const step = ([1,2,2.5,5,10].find(x => x * base >= peak / 4) || 10) * base;
    const max = step * 4, x = i => left + i * (right-left) / 23;
    const y = kw => bottom - kw / (1000 * max) * (bottom-top);
    ctx.font = "11px Segoe UI, sans-serif"; ctx.fillStyle = "#526966";
    ctx.fillText("MW", 2, 10);
    for (let i=0;i<=4;i++) {
      const py = y(i * step * 1000);
      ctx.strokeStyle = "#dce6e1"; ctx.beginPath(); ctx.moveTo(left,py); ctx.lineTo(right,py); ctx.stroke();
      ctx.textAlign = "right"; ctx.fillText(number(i*step,4),left-6,py+4);
    }
    for (const hour of [0,4,8,12,16,20,23]) {
      ctx.textAlign = hour === 23 ? "right" : "center";
      ctx.fillText(String(hour).padStart(2,"0"),x(hour),h-6);
    }
    const path = key => {ctx.beginPath(); rows.forEach((r,i) => i ? ctx.lineTo(x(i), y(r[key])) : ctx.moveTo(x(i), y(r[key])));};
    path("facility_kw"); ctx.lineTo(right,bottom); ctx.lineTo(left,bottom); ctx.closePath();
    const gradient = ctx.createLinearGradient(0,top,0,bottom);
    gradient.addColorStop(0,"#16835928"); gradient.addColorStop(1,"#16835903"); ctx.fillStyle = gradient; ctx.fill();
    ctx.lineJoin = "round";
    for (const [key,color] of [["generation_kw","#ab6b05"],["grid_import_kw","#47769f"],["facility_kw","#00694f"]]) {
      path(key); ctx.strokeStyle = color; ctx.lineWidth = 2.3; ctx.stroke();
    }
  }
  function compare() {
    const target = el("comparison"); target.replaceChildren();
    if (!baseline || !result) {target.append("Choose a saved run to see the difference.");return;}
    const a=result.summary, b=baseline.summary;
    const delta = (n,format) => (n>0?"+":n<0?"−":"") + format(Math.abs(n));
    target.append(line("Peak demand",delta(a.peak_mw-b.peak_mw,v=>number(v)+" MW")),
      line("Grid purchases",delta(a.grid_cost_eur-b.grid_cost_eur,euro)),
      line("Unserved energy",delta(a.unserved_mwh-b.unserved_mwh,v=>number(v)+" MWh")));
  }
  function render() {
    const s = result.summary;
    el("study-title").textContent = result.inputs.name;
    el("peak").textContent = number(s.peak_mw)+" MW"; el("pue").textContent = s.pue.toFixed(2);
    el("cost").textContent = euro(s.grid_cost_eur); el("grid-energy").textContent = number(s.grid_mwh)+" MWh imported";
    const cap = el("capacity");
    cap.classList.toggle("warn",!s.electrically_feasible || !s.thermally_feasible);
    cap.textContent = [
      s.electrically_feasible ? "Electrical demand served in all 24 hours." : number(s.unserved_mwh,3)+" MWh of electrical demand unserved.",
      s.thermally_feasible ? "Cooling met the modeled heat load." : number(s.unmet_heat_mwh_th,3)+" MWhth of cooling shortfall.",
    ].join(" ");
    const mixes = [["IT equipment","it",s.it_mwh],["Cooling","cooling",s.cooling_mwh],["Electrical losses & auxiliaries","other",s.other_mwh]];
    const bar=el("energy-bar"), list=el("energy-list"); bar.replaceChildren();list.replaceChildren();
    for(const [name,key,val] of mixes) {
      const part=document.createElement("span"); part.className="mix-"+key; part.style.width=(100*val/s.facility_mwh)+"%";bar.append(part);
      list.append(line(name,number(val)+" MWh"));
    }
    list.append(line("Total demand",number(s.facility_mwh)+" MWh"));
    el("hourly").replaceChildren(...result.hours.map(row=>{
      const tr=document.createElement("tr");
      for (const val of [row.hour,...["it_kw","facility_kw","grid_import_kw","generation_kw","battery_energy_kwh","unserved_kw"].map(k=>number(row[k]/1000,3))]) {
        const td=document.createElement("td");td.textContent=val;tr.append(td);
      }return tr;
    }));
    el("provenance").textContent="Model version "+result.model+" · ASVA Data Center Simulator · illustrative inputs.";
    draw();compare();actions();
  }
  async function run() {
    if (!form.reportValidity()) return;
    const version=++seriesRequest;
    busy=true;actions();msg("Running the 24-hour simulation…");
    try {
      const next = await api("/api/simulate",read()); if(version!==seriesRequest)return;
      result=next;dirty=false;saveKey=null;render();msg("Simulation complete · illustrative operating day");
    } catch(e) {if(version===seriesRequest){dirty=true;msg(e.message,true);}}
    finally {if(version===seriesRequest){busy=false;actions();}}
  }
  async function loadStudy(id) {
    const version=++seriesRequest;busy=true;actions();
    try {
      const entry=await api("/api/studies/"+id); if(version!==seriesRequest)return;
      result=entry.result;fill(result.inputs);el("preset").value="";
      dirty=false;saveKey="saved";render();msg("Loaded saved result · "+new Date(entry.created).toLocaleString());
      el("library").close();
    } catch(e) {if(version===seriesRequest)msg(e.message,true);}
    finally {if(version===seriesRequest){busy=false;actions();}}
  }
  async function refreshStudies() {
    const rows=await api("/api/studies"), select=el("baseline"), prior=select.value;
    putOptions(select,[["","Select a saved baseline"],...rows.map(r=>[r.id,r.name+" · "+new Date(r.created).toLocaleString()])]);
    select.value=prior;
    el("saved-list").replaceChildren();
    if(!rows.length)el("saved-list").append("No studies saved yet.");
    for(const r of rows) {
      const b=document.createElement("button"), time=document.createElement("small");
      b.className="saved";b.append(r.name);time.textContent=new Date(r.created).toLocaleString();b.append(time);
      b.onclick=()=>loadStudy(r.id);el("saved-list").append(b);
    }
  }
  el("save").onclick=async()=>{
    if(!result||dirty||busy)return;
    const version=seriesRequest; busy=true;actions();
    try {
      saveKey ||= crypto.randomUUID();await api("/api/studies",{id:saveKey,inputs:result.inputs});
      if(version===seriesRequest){saveKey="saved";msg("Study saved on this workstation.");}
      await refreshStudies();
    } catch(e){if(version===seriesRequest)msg(e.message,true);}
    finally{if(version===seriesRequest){busy=false;actions();}}
  };
  el("baseline").onchange=async()=>{
    const id=el("baseline").value, version=++baselineRequest;
    baseline=null;compare();
    if(!id)return;
    try{const item=await api("/api/studies/"+id);if(version===baselineRequest){baseline=item.result;compare();}}
    catch(e){if(version===baselineRequest)msg(e.message,true);}
  };
  el("studies").onclick=async()=>{el("library").showModal();try{await refreshStudies();}catch(e){el("saved-list").textContent=e.message;}};
  el("close").onclick=()=>el("library").close();
  el("export").onclick=()=>{
    if(!result||dirty)return;
    const keys=Object.keys(result.hours[0]), text=[keys.join(","),...result.hours.map(r=>keys.map(k=>r[k]).join(","))].join("\r\n")+"\r\n";
    const url=URL.createObjectURL(new Blob([text],{type:"text/csv;charset=utf-8"}));
    const a=document.createElement("a");a.href=url;a.download=(result.inputs.name.replace(/[^\p{L}\p{N}-]+/gu,"-").slice(0,64)||"facility")+"-hourly.csv";
    a.click();setTimeout(()=>URL.revokeObjectURL(url),2000);
  };
  form.oninput=e=>{if(e.target.id!=="preset")edit();};
  form.onsubmit=e=>{e.preventDefault();void run();};
  el("preset").onchange=()=>{const p=catalog.presets[el("preset").value];if(p){fill(p);void run();}};
  new ResizeObserver(draw).observe(el("chart"));
  async function init() {
    try {
      catalog=await api("/api/catalog");
      putOptions(el("preset"),[["","Custom design"],...Object.entries(catalog.presets).map(([k,p])=>[k,p.name])]);
      putOptions(el("cooling"),Object.entries(catalog.cooling));putOptions(el("profile"),Object.entries(catalog.profiles));
      for(const [k,[min,max]] of Object.entries(catalog.limits)){el(k).min=min;el(k).max=max;}
      el("preset").value="inference";fill(catalog.presets.inference);
      await run();await refreshStudies();
    } catch(e){msg(e.message,true);}
  }
  void init();
})();
