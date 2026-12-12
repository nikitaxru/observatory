import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

const el = selector => document.querySelector(selector);
const stage = el('#stage'), fallback = el('#fallback'), stamp = el('#stamp');
const list = el('select'), toggle = el('#parts');
const scene = new THREE.Scene();
const camera = new THREE.OrthographicCamera(-1,1,1,-1,0.01,1500);
const loader = new GLTFLoader();
const ray = new THREE.Raycaster();
let index = 0, view = 0, visible = true, model, renderer, controls, selected;
const labels = [
  ['Управление куполом','Pico, входы датчиков и блокировки приводов. Место J10 под дополнительный датчик оставлено свободным.'],
  ['Защита измерителя','Отключает измеритель от пластин на время работы привода заслонки. Двигатель через эту плату не питается.']
];
const poses = [[0.48,1.62,0.94],[0,1,0.00001],[0,-1,0.00001]];
function group(selector, action) {
  const buttons = [...el(selector).querySelectorAll('button')];
  buttons.forEach((button,i) => button.onclick = () => action(i));
  return k => buttons.forEach((button,i) => button.setAttribute('aria-pressed',i === k));
}
const pressBoard = group('#boards', choose);
const pressView = group('#views', reset);
group('#zoom', n => {
  if (n === 1) return reset(view);
  camera.zoom = THREE.MathUtils.clamp(camera.zoom * (n ? 1.35 : 1/1.35), 0.45, 12);
  camera.updateProjectionMatrix();
  draw();
});

function draw() {
  if (renderer && model) renderer.render(scene,camera);
}
function resize() {
  if (!renderer) return;
  const w = stage.clientWidth, h = stage.clientHeight;
  const [x,z] = boards[index].size_mm;
  const diagonal = Math.hypot(x,z);
  const [width,height] = view ? [x,z] : [diagonal, z * 0.98 + x * 0.23 + 8];
  const units = Math.max(width / w,height / h) * 0.59;
  camera.left = -w * units; camera.right = w * units;
  camera.top = h * units; camera.bottom = -h * units;
  camera.updateProjectionMatrix();
  renderer.setSize(w,h,false);
  draw();
}
function reset(n) {
  view = n;
  pressView(view);
  if (!renderer) {
    fallback.src = 'data:image/png;base64,' + boards[index].views[view];
    stamp.textContent = '';
    return;
  }
  camera.position.set(...poses[view]).normalize().multiplyScalar(350);
  camera.zoom = 1;
  controls.target.set(0,0,0);
  controls.update();
  resize();
}

function select(ref) {
  const item = ref && model?.getObjectByName(ref);
  [selected, item].forEach((obj, i) => {
    if (!obj || !obj.name) return;
    obj.traverse(o => {
      if (!o.isMesh) return;
      if (i) o.material.emissive.setHex(0xe45208);
      else o.material.emissive.setHex(0);
    });
  });
  selected = ref ? item : null;
  list.value = ref || '';
  stamp.textContent = ref ? ref + '   /   ' + boards[index].values[ref] : 'DDW   /   ' + boards[index].id.toUpperCase();
  draw();
}
function showParts(show) {
  visible = show;
  for (const child of model.children) if (boards[index].values[child.name]) child.visible = show;
  toggle.textContent = show ? 'Скрыть компоненты' : 'Показать компоненты';
  list.disabled = !show;
  select('');
}
list.onchange = () => select(list.value);
toggle.onclick = () => showParts(!visible);

function stills() {
  renderer?.domElement.remove();
  renderer = null;
  fallback.hidden = false;
  el('#zoom').hidden = el('#part').hidden = true;
  el('#help').textContent = 'WebGL 2 недоступен. Выберите один из трёх видов KiCad.';
  reset(view);
}

async function choose(next) {
  index = next;
  pressBoard(index);
  const board = boards[index];
  el('h1').textContent = board.id.replace('-', ' ');
  el('#kind').textContent = labels[index][0];
  el('#summary').textContent = labels[index][1];
  el('#size').textContent = board.size_mm.join(' × ').replaceAll('.',',') + ' мм';
  el('#layers').textContent = board.layers;
  el('#count').textContent = board.components;
  if (!renderer) return reset(view);
  if (model) { select(''); scene.remove(model); model = null; }
  list.disabled = toggle.disabled = true;
  try {
    if (!board.scene) {
      const bytes = Uint8Array.from(atob(board.glb), c => c.charCodeAt(0));
      const gltf = await loader.parseAsync(bytes.buffer, '');
      const root = gltf.scene.children[0];
      root.traverse(child => {
        if (!child.isMesh) return;
        const mat = child.material = child.material.clone();
        mat.metalness = Math.min(mat.metalness,0.28);
        mat.roughness = Math.max(mat.roughness,0.48);
        // KiCad exports two translucent green mask surfaces, without names.
        if (mat.transparent && mat.color.g > mat.color.r && mat.color.g > mat.color.b) {
          mat.color.setHex(0x145244);
          mat.transparent = false;
          mat.depthWrite = true;
          mat.opacity = 1;
        }
      });
      const centre = new THREE.Box3().setFromObject(root).getCenter(new THREE.Vector3());
      root.scale.setScalar(1000);
      root.position.copy(centre).multiplyScalar(-1000);
      board.scene = root;
    }
    if (index !== next || !renderer) return;
    model = board.scene;
    scene.add(model);
    const refs = model.children.map(c => c.name).filter(ref => board.values[ref])
      .sort((a,b) => a.localeCompare(b,'en',{numeric:true}));
    if (refs.length !== board.components) throw Error('Wrong part count');
    list.replaceChildren(new Option('Выделить компонент…',''),
      ...refs.map(ref => new Option(ref+' · '+board.values[ref],ref)));
    toggle.disabled = false;
    showParts(visible);
    reset(view);
  } catch (error) {
    console.error(error);
    stills();
  }
}

function init() {
  try {
    renderer = new THREE.WebGLRenderer({alpha:true, antialias:true});
  } catch { return stills(); }
  renderer.setPixelRatio(Math.min(devicePixelRatio,2));
  const canvas = renderer.domElement;
  stage.prepend(canvas);
  canvas.addEventListener('webglcontextlost',stills);
  scene.add(new THREE.HemisphereLight(0xf7faff,0xf2f6ff,1.65));
  for (const [x,y,z,power] of [[-2,4,1,2.1],[3,2,-2,0.9],[-2,-4,1,1.6]]) {
    const light = new THREE.DirectionalLight(0xfff6e8,power);
    light.position.set(x,y,z);
    scene.add(light);
  }
  controls = new OrbitControls(camera,canvas);
  controls.minZoom = 0.45;
  controls.maxZoom = 12;
  controls.zoomToCursor = true;
  controls.addEventListener('change',draw);
  let down;
  canvas.addEventListener('pointerdown',e => down = [e.clientX,e.clientY]);
  canvas.addEventListener('pointerup',e => {
    if (!model || !visible || !down || Math.hypot(e.clientX-down[0],e.clientY-down[1])>4) return;
    const r = canvas.getBoundingClientRect();
    ray.setFromCamera({x:2*(e.clientX-r.left)/r.width-1, y:1-2*(e.clientY-r.top)/r.height},camera);
    let obj = ray.intersectObject(model,true)[0]?.object;
    while (obj && obj.parent !== model) obj = obj.parent;
    select(obj && boards[index].values[obj.name] ? obj.name : '');
  });
  new ResizeObserver(resize).observe(stage);
}
init();
choose(0);
