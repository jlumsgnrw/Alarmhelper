"""Aussehen der Weboberfläche: Stylesheet, Skripte und Navigation.

Gestaltung: ruhig und sachlich wie ein Einsatzprotokoll. Eine neutrale, warme Grundfläche,
feine Linien statt Kästen, ein einziger Akzent (Rot) für das, was Aufmerksamkeit braucht.
Alles in Systemschrift und ohne externe Dateien, denn der Alarmhelper läuft im lokalen Netz.
"""

# (Adresse, Beschriftung am PC, Beschriftung am Handy)
TABS = [
    ("/", "Alarme", "Alarme"),
    ("/people", "Personen", "Personen"),
    ("/groups", "Gruppen", "Gruppen"),
    ("/status", "Letzter Alarm", "Anzeige"),
    ("/settings", "Einstellungen", "Optionen"),
]

CSS = """
:root{--bg:#f6f5f2;--fg:#1c1b19;--muted:#6b6860;--line:#dcd9d1;--field:#fff;--accent:#b3261e;
--ok:#1f7a3d;--warn:#946200;--info:#1f5fae;--warnbg:#fbf1d6;--badbg:#f9dedc}
@media (prefers-color-scheme:dark){:root{--bg:#141413;--fg:#ecebe6;--muted:#9b9890;--line:#34332f;--field:#1d1d1b;
--accent:#e5534b;--ok:#4cc17a;--warn:#e0b04a;--info:#6ea8f0;--warnbg:#3a3013;--badbg:#431c1a}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;color-scheme:light dark}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 "Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,Roboto,sans-serif;font-variant-numeric:tabular-nums}
a{color:inherit;text-decoration-color:var(--line);text-underline-offset:.2em}
a:hover{text-decoration-color:currentColor}
:focus-visible{outline:2px solid var(--info);outline-offset:2px}
header{border-bottom:1px solid var(--line);padding:0 16px}
.bar{max-width:62rem;margin:0 auto;display:flex;align-items:center;gap:24px;min-height:52px}
.brand{font-weight:700;letter-spacing:.01em;text-decoration:none}
.tabs{display:flex;gap:4px;flex:1}
.tabs a{white-space:nowrap;padding:15px 12px 12px;text-decoration:none;border-bottom:3px solid transparent;color:var(--muted);font-weight:600}
.tabs a:hover{color:var(--fg)}
.tabs a[aria-current]{color:var(--fg);border-color:var(--accent)}
.bar form{margin:0 0 0 auto}.bar form button{border:0;background:none;min-height:0;padding:8px 0;color:var(--muted);font-weight:600}
.env{padding:6px 16px;font-size:.875rem;border-bottom:1px solid var(--line);background:var(--warnbg)}
.env.bad{background:var(--badbg)}.env.ok{background:none;color:var(--muted)}
.env div{max-width:62rem;margin:0 auto}
main{max-width:62rem;margin:0 auto;padding:24px 16px 48px}
main.narrow{max-width:26rem}
h1{font-size:1.75rem;line-height:1.15;margin:0 0 24px;font-weight:700;letter-spacing:-.01em}
h2{font-size:1.125rem;line-height:1.3;margin:0 0 12px;font-weight:700}
p{margin:0 0 12px}
section{border-top:1px solid var(--line);padding:24px 0}
.hint,small{color:var(--muted);font-size:.875rem}
code{font:.875em ui-monospace,Consolas,monospace;background:var(--field);border:1px solid var(--line);border-radius:4px;padding:1px 5px;overflow-wrap:anywhere}
table{border-collapse:collapse;width:100%}
th,td{text-align:left;padding:10px 12px 10px 0;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:.75rem;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);font-weight:600;border-bottom-color:var(--muted)}
table:has(tr[class]) :is(td,th):first-child{padding-left:12px}
tr.zugesagt td:first-child{box-shadow:inset 3px 0 var(--ok)}
tr.abgesagt td:first-child,tr.nicht_erreicht td:first-child,tr.abgemeldet td:first-child,tr.optout td:first-child{box-shadow:inset 3px 0 var(--accent)}
tr.divera_antwort td:first-child{box-shadow:inset 3px 0 var(--info)}
tr.ruft_an td:first-child,tr.im_gespraech td:first-child,tr.wartet td:first-child,tr.wartet_divera td:first-child{box-shadow:inset 3px 0 var(--warn)}
td form{display:inline;margin:0}
input,select,textarea,button{font:inherit;color:inherit}
input:not([type=checkbox]):not([type=hidden]),select,textarea{background:var(--field);border:1px solid var(--line);border-radius:6px;padding:10px 12px;min-height:44px;max-width:100%;margin:2px 0}
input[type=checkbox]{width:1.1rem;height:1.1rem;margin:0 .45rem 0 0;vertical-align:-.15em;accent-color:var(--accent)}
textarea,input.wide{width:100%}
label{display:inline-block;margin:0 16px 8px 0}
label>input:not([type=checkbox]),label>select{display:block;margin-top:4px}
button{min-height:44px;padding:0 16px;border:1px solid var(--line);background:var(--field);border-radius:6px;font-weight:600;cursor:pointer}
button:hover{border-color:var(--muted)}
td button{min-height:34px;padding:0 12px;font-size:.875rem}
.big{background:var(--accent);border-color:var(--accent);color:#fff;padding:0 24px}
.big:hover{filter:brightness(.92);border-color:var(--accent)}
.error{color:var(--accent);font-weight:600}
.chips{margin:8px 0 12px}
.chip{display:inline-flex;align-items:center;gap:8px;min-height:44px;margin:0 8px 8px 0;padding:0 14px;border:1px solid var(--line);border-radius:999px;background:var(--field);cursor:pointer}
.chip input{margin:0}
.chip:has(input:checked){border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent)}
.pick{columns:15rem;max-height:24rem;overflow:auto;margin:8px 0}.pick label{display:block;margin:0;padding:4px 0}
.jump{display:flex;flex-wrap:wrap;gap:4px 16px;margin:0 0 8px;font-size:.9375rem}
.state{display:inline-flex;align-items:center;gap:8px;font-weight:600}
.state::before{content:"";width:.6rem;height:.6rem;border-radius:50%;background:var(--muted)}
.state.laeuft::before{background:var(--warn)}.state.abgeschlossen::before{background:var(--ok)}
.state.abgebrochen::before,.state.unterbrochen::before,.state.fehler::before{background:var(--accent)}
.meta{color:var(--muted);margin:0 0 4px}.lead{font-size:1.25rem;line-height:1.35;margin:0 0 16px;overflow-wrap:anywhere}
.stats{display:flex;flex-wrap:wrap;gap:0 32px;margin:16px 0 8px}
.stat{min-width:6.5rem;padding:8px 0}
.stat b{display:block;font-size:2.5rem;line-height:1.05;font-weight:700}
.stat span{font-size:.75rem;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
.stat.yes b{color:var(--ok)}.stat.no b,.stat.lost b{color:var(--accent)}.stat.divera b{color:var(--info)}.stat.open b{color:var(--warn)}
.stat.zero b{opacity:.3}
.panel{border-top:1px solid var(--line)}
.panel summary{display:flex;flex-wrap:wrap;align-items:center;gap:4px 16px;padding:16px 0;cursor:pointer;list-style:none}
.panel summary::-webkit-details-marker{display:none}
.panel summary::before{content:"";width:.5rem;height:.5rem;border-right:2px solid var(--muted);border-bottom:2px solid var(--muted);transform:rotate(-45deg);transition:transform .12s}
.panel[open]>summary::before{transform:rotate(45deg)}
.panel summary .t{font-size:1.125rem;font-weight:700;min-width:14rem}
.panel summary .s{color:var(--muted);font-size:.875rem;overflow-wrap:anywhere}
.panel .body{padding:0 0 24px 24px}
.panel .body form{margin:0 0 16px}
.fields{display:grid;grid-template-columns:repeat(auto-fill,minmax(17rem,1fr));gap:12px 24px;align-items:end;margin:0 0 14px}
.fields[hidden]{display:none}
.fields label{display:block;margin:0;min-width:0}
.fields input:not([type=checkbox]):not([type=hidden]),.fields select{width:100%}
.fields .check{align-self:center;padding:6px 0}
.fields .full{grid-column:1/-1}
.sub{margin:20px 0 10px;font-size:.75rem;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--muted)}
.bottom{display:none}
@media (max-width:820px){
 header{padding:0 16px}.bar{min-height:48px}.tabs{display:none}
 main{padding:16px 16px 96px}
 h1{font-size:1.5rem;margin-bottom:16px}
 section{padding:20px 0}
 .bottom{display:flex;position:fixed;left:0;right:0;bottom:0;z-index:5;background:var(--bg);border-top:1px solid var(--line);padding-bottom:env(safe-area-inset-bottom)}
 .bottom a{flex:1;text-align:center;padding:14px 2px 12px;font-size:.8125rem;font-weight:600;text-decoration:none;color:var(--muted)}
 .bottom a[aria-current]{color:var(--fg);box-shadow:inset 0 3px var(--accent)}
 input:not([type=checkbox]):not([type=hidden]),select,textarea{font-size:16px;width:100%}
 label>input:not([type=checkbox]){width:100%}
 button{min-height:48px}.big{width:100%}
 td button{min-height:40px}
 .panel .body{padding-left:0}.panel summary .t{min-width:0;flex:1}.panel summary .s{flex-basis:100%;padding-left:24px}
 .fields{grid-template-columns:1fr}
 .stats{gap:0 16px}.stat{min-width:0;flex:1 1 28%}.stat b{font-size:2rem}
 .stack,.stack tbody,.stack tr,.stack td{display:block}
 .stack tr.head{display:none}
 .stack tr{padding:12px 0;border-bottom:1px solid var(--line)}
 .stack td{border:0;padding:2px 0}
 .stack td[data-label]:not([data-label=""])::before{content:attr(data-label) ": ";color:var(--muted);font-size:.8125rem}
 .stack td:first-child{font-weight:700;font-size:1.0625rem;padding-left:0!important;box-shadow:none!important}
 .stack td:first-child::before{content:none!important}
 .stack td:last-child:has(form){padding-top:8px}
 .stack tr.zugesagt{border-left:3px solid var(--ok)}
 .stack tr.abgesagt,.stack tr.nicht_erreicht,.stack tr.abgemeldet,.stack tr.optout{border-left:3px solid var(--accent)}
 .stack tr.divera_antwort{border-left:3px solid var(--info)}
 .stack tr.ruft_an,.stack tr.im_gespraech,.stack tr.wartet,.stack tr.wartet_divera{border-left:3px solid var(--warn)}
 .stack tr[class]:not(.head){padding-left:12px}
}
"""

# Gilt für alle Seiten: Rückfragen als Pop-up, nach dem Absenden an derselben Stelle bleiben,
# Tabellen am Handy als Liste, Suchfeld für lange Listen.
SCRIPT = """<script>
const saved=JSON.parse(sessionStorage.getItem('scroll')||'null'); sessionStorage.removeItem('scroll');
if(saved&&saved.p===location.pathname){history.scrollRestoration='manual'; scrollTo(0,saved.y);}
document.addEventListener('submit',ev=>{
 const q=ev.target.dataset.confirm;
 if(q&&!confirm(q)){ev.preventDefault();return;}
 sessionStorage.setItem('scroll',JSON.stringify({p:location.pathname,y:scrollY}));
});
window.stack=t=>{
 const head=t.querySelector('tr:has(th)'); if(!head)return;
 const names=[...head.children].map(c=>c.textContent.trim());
 head.classList.add('head'); t.classList.add('stack');
 for(const r of t.rows){if(r!==head)[...r.cells].forEach((c,i)=>c.dataset.label=names[i]||'');}
};
document.querySelectorAll('table').forEach(window.stack);
const find=document.getElementById('find');
if(find)find.addEventListener('input',()=>{
 const q=find.value.toLowerCase();
 for(const r of document.querySelectorAll('#list tr:not(.head)'))
  if(r.querySelector('th'))continue; else r.hidden=!r.textContent.toLowerCase().includes(q);
});
</script>"""

ALARM_SCRIPT = """<script>
const L=%s, S=%s;
async function load(){
 const r=await fetch('%s'); if(!r.ok||r.redirected)return;
 const a=await r.json(), p=a.recipients||[], c=a.counts||{}, n=s=>p.filter(x=>x.status===s).length;
 const sum=document.getElementById('sum');
 if(!a.id){sum.textContent='Noch kein Alarm.';return;}
 document.getElementById('head').textContent=new Date(a.created*1000).toLocaleString('de-DE')+' · '+a.source+' · '+a.groups;
 document.getElementById('text').textContent=a.text||'Sprachaufnahme vom Anrufer';
 const make=(tag,cls,content)=>{const el=document.createElement(tag); el.className=cls; if(content!==undefined)el.textContent=content; return el;};
 const stats=make('div','stats');
 for(const [cls,label,value,optional] of [
   ['yes','kommen',c.yes], ['no','kommen nicht',c.no],
   ['open','noch offen',a.status==='laeuft'?c.open:0,a.status!=='laeuft'],
   ['divera','in DIVERA geantwortet',c.divera,!c.divera], ['lost','nicht erreicht',c.lost],
   ['lost','abgemeldet',c.optout,true], ['','abgebrochen',c.aborted,true],
   ['','übersprungen (Testbetrieb)',c.skipped,true], ['','gesamt',c.total]]){
  if(optional&&!value)continue;
  const t=make('div','stat '+cls+(value?'':' zero')); t.append(make('b','',value),make('span','',label)); stats.append(t);}
 sum.replaceChildren(make('span','state '+a.status,S[a.status]||a.status),stats);
 if((a.etas||[]).length)sum.append(make('p','meta',a.etas.map(([name,count])=>name+': '+count).join(' · ')));
 const b=document.getElementById('rows'); b.replaceChildren();
 for(const x of p){const tr=b.insertRow(); tr.className={yes:'zugesagt',no:'abgesagt',divera:'divera_antwort'}[x.cat]||x.status;
  const cells=[x.name]; if(x.number!==undefined)cells.push(x.number);
  cells.push(x.answer,x.attempts,new Date(x.updated*1000).toLocaleTimeString('de-DE'));
  for(const v of cells) tr.insertCell().textContent=v;}
 window.stack(b.closest('table'));
 const stop=document.getElementById('cancel'); if(stop)stop.hidden=a.status!=='laeuft';
}
setInterval(load,2000); load();
</script>"""

# Einstellungen: welche Kategorien offen sind, bleibt beim Speichern erhalten.
PANEL_SCRIPT = """<script>
const openPanels=new Set(JSON.parse(sessionStorage.getItem('panels')||'[]'));
const panels=[...document.querySelectorAll('details.panel')];
for(const d of panels){
 if(openPanels.has(d.id)||location.hash==='#'+d.id)d.open=true;
 d.addEventListener('toggle',()=>sessionStorage.setItem('panels',JSON.stringify(panels.filter(x=>x.open).map(x=>x.id))));
}
</script>"""
