#!/usr/bin/env python3
"""给 pwa/static/index.html 加 Skills 标签页(幂等)。"""
from pathlib import Path
p = Path("pwa/static/index.html")
b = p.read_text(encoding="utf-8")
if "page-skills" in b:
    print("已有 Skills 页,跳过"); raise SystemExit
b = b.replace('<button class="tab-btn" data-tab="config">',
 '<button class="tab-btn" data-tab="skills">🧩 Skills</button>\n    <button class="tab-btn" data-tab="config">')
page = '''<div class="page" id="page-skills">
  <h3>🧩 Skills 技能中心</h3>
  <input id="skillSearch" placeholder="搜索技能…" style="width:100%" oninput="filterSkills()">
  <select id="skillSelect" size="8" style="width:100%"></select>
  <div id="skillInfo" style="color:#888;font-size:13px"></div>
  <label>输入图片</label><input type="file" id="skillImage" accept="image/*">
  <img id="skillPreview" style="max-width:200px;display:none">
  <input id="skillPrompt" placeholder="提示词(可选)" style="width:100%">
  <button onclick="runSkill()" style="width:100%;padding:10px">🚀 运行</button>
  <div id="skillStatus"></div>
  <pre id="skillResult" style="white-space:pre-wrap"></pre>
</div>
'''
b = b.replace('<div class="page" id="page-heroine">', page + '<div class="page" id="page-heroine">')
b = b.replace("if (tab === 'gallery') loadGallery();",
 "if (tab === 'gallery') loadGallery();\n    if (tab === 'skills') loadSkills();")
js = '''let ALL_SKILLS=[];
async function loadSkills(){const r=await authFetch('/api/skills');const d=await r.json();ALL_SKILLS=d.skills;filterSkills();}
function filterSkills(){const q=(skillSearch.value||'').toLowerCase();const list=ALL_SKILLS.filter(s=>s.includes(q));skillSelect.innerHTML=list.map(s=>`<option>${s}</option>`).join('');skillInfo.textContent='共 '+list.length+' 个技能,云端默认';}
async function runSkill(){let img=null;const f=skillImage.files[0];if(f){img=await new Promise(res=>{const rd=new FileReader();rd.onload=()=>res(rd.result);rd.readAsDataURL(f);});}
skillStatus.textContent='运行中…';
const r=await authFetch('/api/skills/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({skill:skillSelect.value,image:img,prompt:skillPrompt.value})});
const d=await r.json();
const iv=setInterval(async()=>{const rr=await authFetch('/api/skills/task/'+d.task_id);const dd=await rr.json();skillStatus.textContent=dd.status;
if(dd.status==='done'||dd.status==='error'){clearInterval(iv);skillResult.textContent=JSON.stringify(dd,null,2);}},2000);}
</script>'''
b = b.replace("</script>", js, 1)
p.write_text(b, encoding="utf-8")
print("Skills 页已加入")
