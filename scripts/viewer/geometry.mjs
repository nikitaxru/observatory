// Check nominal KiCad model placement. This does not account for production tolerances.
import { Box3, Vector3 } from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';

export async function checkGeometry(board, ipc) {
  const bytes = Uint8Array.from(Buffer.from(board.glb, 'base64'));
  const { scene } = await new GLTFLoader().parseAsync(bytes.buffer, '');
  scene.scale.setScalar(1000); // GLB metres to board millimetres
  scene.updateMatrixWorld(true);
  const boxes = new Map();
  let matched = 0;
  for (const part of scene.children[0].children) {
    const ref = part.name;
    if (!board.values[ref]) continue;
    const box = new Box3().setFromObject(part, true);
    for (const [other, bounds] of boxes) {
      if (bounds.intersectsBox(box)) throw Error(board.id + ': overlapping boxes ' + ref + '/' + other);
    }
    boxes.set(ref, box);
    // IPC-D-356A 317, dimensions in 0.0001 in. Skip vias and unpopulated parts.
    const holes = [];
    for (const line of ipc.split('\n')) {
      if (!line.startsWith('317') || line.slice(20,26).trim() !== ref) continue;
      const [, d, x, y] = /D(\d+)PA00X([+-]\d+)Y([+-]\d+)/.exec(line);
      holes.push({ x: x*0.00254, z: -y*0.00254, radius: d*0.00127, found: false });
    }
    const v = new Vector3();
    part.traverse(child => {
      if (!child.isMesh) return;
      const positions = child.geometry.attributes.position;
      for (let i=0; i<positions.count; i++) {
        v.fromBufferAttribute(positions,i).applyMatrix4(child.matrixWorld);
        if (v.y >= -0.05) continue;
        // Below the board. Allow 3 µm for quantisation and mesh approximation.
        const hole = holes.find(h => Math.hypot(h.x-v.x,h.z-v.z) <= h.radius+0.003);
        if (!hole) throw Error(board.id + ': misplaced model pin ' + ref);
        hole.found = true;
      }
    });
    if (holes.some(h => !h.found)) throw Error(board.id + ': no pin in through pad ' + ref);
    matched += holes.length;
  }
  if (boxes.size !== board.components) throw Error(board.id + ': missing models');
  console.log(board.id, boxes.size, 'component boxes,', matched, 'through pins aligned');
}
