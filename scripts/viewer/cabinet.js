import * as T from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';

const el = s => document.querySelector(s);
const stage = el('#stage'), list = el('select'), note = el('#note');
const scene = new T.Scene(), camera = new T.OrthographicCamera(-1,1,1,-1,1,4000);
const labels = new T.Group(), lid = new T.Group(), inside = new T.Group(), cables = [];
const {items} = boards;
const ray = new T.Raycaster(), centre = new T.Vector3(215,275,66);
let renderer, controls, mode=0, view=0, selected='';
const draw = () => renderer.render(scene,camera);
const press = (id,key) => el(id).querySelectorAll('button').forEach((b,i)=>b.setAttribute('aria-pressed',i===key));
const clicks = (id,fn) => el(id).querySelectorAll('button').forEach((b,i)=>b.onclick=()=>fn(i));
function resize(){
  const w=stage.clientWidth,h=stage.clientHeight;
  const scale = Math.max(635/w,742/h)*.5;
  Object.assign(camera,{left:-w*scale,right:w*scale,top:h*scale,bottom:-h*scale});
  camera.updateProjectionMatrix();
  renderer.setSize(w,h,false);
  draw();
}
function show(n){
  view=n;
  press('#views',view);
  lid.visible=n===1;
  inside.visible=!lid.visible;
  camera.position.copy(centre).add(new T.Vector3(...[[116,61,1000],[0,0,1000],[0,0,1000]][n]));
  controls.target.copy(centre);
  camera.zoom=1;
  controls.update();
  resize();
}
function setup(n){
  mode=n;
  press('#modes',n);
  el('#route').textContent=n?'Внешний ПК → USB-B → хаб':'LAN → мини-ПК → PC-A → USB-B → хаб';
  el('#how').textContent=n?
    'Снимите перемычку. Подключите внешний ПК к USB-B. Два COM-порта появятся на нём. Запустите ASCOM и программу на этом ПК.':
    'Соедините PC-A и USB-B коротким кабелем. Встроенный ПК ведёт наблюдения. Рабочее место подключается по локальной сети.';
  note.textContent=n?'USB   /   ВНЕШНИЙ ПК':'LAN   /   ВСТРОЕННЫЙ ПК';
  cables.forEach((c,i)=>c.visible=i===mode);
  draw();
}
function choose(ref) {
  selected=ref;
  list.value=ref;
  const p=items[ref];
  el('#part').textContent=p?p.description:'Платы и мосты импортированы из STEP и KiCad. Выберите узел для осмотра.';
  el('#spec').textContent=p?[p.w,p.h,p.depth].join(' × ').replaceAll('.',',')+' мм · отведено':'500 × 650 × 220 мм · ЩМП-3';
  if(p && view===1) show(0);
  scene.traverse(mesh=>{
    if(mesh.isMesh && mesh.userData.ref) mesh.material.emissive.setHex(mesh.userData.ref===ref?0xb45609:0);
  });
  draw();
}
function text(parent,name,x,y,z,w,h,fg='#effaff',bg='#132736'){
  const canvas=document.createElement('canvas');
  canvas.width=Math.round(8*w); canvas.height=Math.round(8*h);
  const c=canvas.getContext('2d');
  c.fillStyle=bg; c.fillRect(0,0,canvas.width,canvas.height);
  c.fillStyle=fg; c.font='600 '+Math.round(5.3*h)+'px system-ui,sans-serif';
  c.textAlign='center'; c.textBaseline='middle'; c.fillText(name,4*w,4*h,7.5*w);
  const tex=new T.CanvasTexture(canvas); tex.colorSpace=T.SRGBColorSpace;
  const plane=new T.Mesh(new T.PlaneGeometry(w,h),new T.MeshBasicMaterial({map:tex}));
  plane.position.set(x,y,z); parent.add(plane);
  return plane;
}
function front(){
  text(lid,'DDW   /   OBSERVATORY',209,536,194,352,38,'#8ef1d9','#1a303e');
  text(lid,'LX90   •   AUDIOSTAR',209,496,194,225,23);
  for(const [s,x] of [['LAN',38],['PC-A',116],['USB-B',202],['RS-232',303]]) text(lid,s,x,456,194,66,19);
  for(const [s,x] of [['СТОП',65],['ВЗВОД',193],['КЛЮЧ',315]]) text(lid,s,x,61,194,93,21);
  for(const [i,points] of [
    [[116,416,202],[116,416,239],[128,343,240],[187,343,240],[202,416,239],[202,416,202]],
    [[202,416,202],[202,415,248],[242,327,240],[365,315,237],[440,300,235]]
  ].entries()){
    const curve=new T.CatmullRomCurve3(points.map(p=>new T.Vector3(...p)));
    const group=new T.Group(), color=i?0xf7be65:0x6fe1d0;
    group.add(new T.Mesh(new T.TubeGeometry(curve,55,4,10),new T.MeshStandardMaterial({color})));
    for (const x of i?[202]:[116,202]){
      const plug=new T.Mesh(new T.BoxGeometry(18,15,31),new T.MeshStandardMaterial({color}));
      plug.position.set(x,416,217); group.add(plug);
    }
    text(group,i?'К ВНЕШНЕМУ ПК':'ПЕРЕМЫЧКА USB',202,271,194,206,23,i?'#ffd197':'#86edda');
    cables.push(group); lid.add(group);
  }
}

async function read(blob){
  const bytes=Uint8Array.from(atob(blob),c=>c.charCodeAt(0));
  return (await new GLTFLoader().parseAsync(bytes.buffer,'')).scene;
}
function finish(group,ref) {
  group.traverse(o=>{
    if(!o.isMesh)return;
    const m=o.material=o.material.clone();
    if(items[ref]) o.userData.ref=ref;
    m.metalness=Math.min(.28,m.metalness); m.roughness=Math.max(m.roughness,.55);
    if(m.transparent && m.color.g>m.color.r && m.color.g>m.color.b){
      m.color.setHex(0x145244);
      m.transparent=false; m.depthWrite=true; m.opacity=1;
    }
  });
}
async function init(){
  renderer=new T.WebGLRenderer({alpha:true,antialias:true});
  renderer.setPixelRatio(Math.min(devicePixelRatio,2));
  stage.prepend(renderer.domElement);
  controls=new OrbitControls(camera,renderer.domElement);
  controls.minZoom=.5; controls.maxZoom=16; controls.zoomToCursor=true;
  controls.addEventListener('change',draw);
  scene.add(inside,lid,new T.HemisphereLight(0xffffff,0xd1e4fc,1.45));
  inside.add(labels);
  for(const [x,y,z,power] of [[-2,4,6,2.05],[4,1,1,1.2],[1,1,-4,.9]]){
    const light=new T.DirectionalLight(0xfff8ef,power);
    light.position.set(x,y,z); scene.add(light);
  }
  const root=(await read(boards.frame)).children[0];
  for(const child of [...root.children]){
    const ref=child.name.split('_')[0];
    finish(child,ref);
    if(ref==='door') lid.add(child);
    else if(ref.startsWith('shell')) scene.add(child);
    else inside.add(child);
  }
  list.add(new Option('Все узлы',''));
  for(const [ref,p] of Object.entries(items)){
    list.add(new Option(ref+'  ·  '+p.name,ref));
    if(p.glb){
      const g=await read(p.glb);
      g.scale.setScalar(1000); g.rotation.x=Math.PI/2;
      g.position.set(...p.origin); finish(g,ref); inside.add(g);
    }
    const width=Math.min(136,Math.max(38,p.w-2));
    const name=['PC','H1','U1','A1','A2','K0','K1','X1','X2'].includes(ref)?ref+' '+p.name:ref;
    const board=['A1','A2','G1','G2'].includes(ref);
    const tag=text(labels,name,p.x+p.w/2,board?p.y-12:p.y+p.h/2,p.depth+1,width,16);
    tag.userData.tag=ref;
  }
  front();
  clicks('#modes',n=>{setup(n);show(1)});
  clicks('#views',show);
  el('#home').onclick=()=>{choose('');show(view)};
  el('#tags').onclick=()=>{
    if(view===1)show(0);
    labels.visible=!labels.visible;
    el('#tags').textContent=labels.visible?'Скрыть метки':'Показать метки';
    draw();
  };
  for(const [id,factor] of [['#minus',1/1.4],['#plus',1.4]]) el(id).onclick=()=>{
    camera.zoom=T.MathUtils.clamp(camera.zoom*factor,.5,16);
    camera.updateProjectionMatrix();draw();
  };
  list.onchange=()=>choose(list.value);
  let start;
  const canvas=renderer.domElement;
  canvas.onpointerdown=e=>start=[e.clientX,e.clientY];
  canvas.onpointerup=e=>{
    if(!start||view===1||Math.hypot(e.clientX-start[0],e.clientY-start[1])>5)return;
    const b=canvas.getBoundingClientRect();
    ray.setFromCamera({x:(e.clientX-b.left)/b.width*2-1,y:1-(e.clientY-b.top)/b.height*2},camera);
    const hit=ray.intersectObject(inside,true).find(h=>!h.object.userData.tag||labels.visible)?.object;
    choose(hit?.userData.ref||hit?.userData.tag||'');
  };
  new ResizeObserver(resize).observe(stage);
  choose(''); setup(0); show(0);
}
init().catch(err=>{note.textContent='Нужен WebGL 2. Откройте также cabinet.png';console.error(err)});
