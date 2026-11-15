import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import type { AssistantStatus } from '../types';

export interface VoiceSceneController {
  setStatus: (status: AssistantStatus) => void;
  setLevelGetter: (fn: () => { input: number; output: number }) => void;
  resetCamera: () => void;
  dispose: () => void;
}

// Pre-allocated math helpers (zero GC inside the render loop)
const _vec3 = new THREE.Vector3();
const _pos = new THREE.Vector3();
const _defaultCamPos = new THREE.Vector3(0, 0.15, 5.45);
const _defaultTarget = new THREE.Vector3(0, 0, 0);

const _targetHot = new THREE.Color();
const _targetPrimary = new THREE.Color();
const _targetDeep = new THREE.Color();

interface PaletteTriplet {
  hot: number;
  primary: number;
  deep: number;
}

const STATE_PALETTES: Record<AssistantStatus, PaletteTriplet> = {
  idle: { hot: 0xb8ffd8, primary: 0x16f480, deep: 0x055e33 },
  connecting: { hot: 0xd8fff0, primary: 0x22ff88, deep: 0x067a42 },
  listening: { hot: 0x9dffca, primary: 0x00e676, deep: 0x045d31 },
  thinking: { hot: 0xd4ff9e, primary: 0x39ff6a, deep: 0x0c7a38 },
  speaking: { hot: 0xc8ffe4, primary: 0x22ff88, deep: 0x066d3b },
  error: { hot: 0xfecaca, primary: 0xef4444, deep: 0x991b1b },
};

function detectSoftwareWebGL(): boolean {
  try {
    const canvas = document.createElement('canvas');
    const gl = canvas.getContext('webgl2');
    if (!gl) return true;
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    const param = ext ? ext.UNMASKED_RENDERER_WEBGL : gl.RENDERER;
    const gpu = String(gl.getParameter(param) || '');
    gl.getExtension('WEBGL_lose_context')?.loseContext();
    return /SwiftShader|llvmpipe|softpipe|Software|Basic Render/i.test(gpu);
  } catch {
    return true;
  }
}

function createCoreGlowTexture(): THREE.CanvasTexture {
  const size = 512;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d')!;
  const cx = size / 2;
  const cy = size / 2;

  const grad = ctx.createRadialGradient(cx, cy, 4, cx, cy, size * 0.5);
  grad.addColorStop(0.0, 'rgba(184, 255, 216, 0.14)');
  grad.addColorStop(0.24, 'rgba(22, 244, 128, 0.07)');
  grad.addColorStop(0.55, 'rgba(5, 94, 51, 0.025)');
  grad.addColorStop(1.0, 'rgba(0, 0, 0, 0)');

  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, size, size);

  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

function createGoldenArcRingTexture(
  maxAnisotropy: number,
  seedOffset: number
): THREE.CanvasTexture {
  const size = 1024;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d')!;
  ctx.clearRect(0, 0, size, size);

  const cx = size / 2;
  const cy = size / 2;

  // Deterministic pseudo-random helper
  let s = 1337 + seedOffset * 97;
  const rand = () => {
    s = (s * 16807) % 2147483647;
    return (s - 1) / 2147483646;
  };

  // Segmented irregular holographic green arcs
  const ringRadii = [340, 388, 432, 468];
  ringRadii.forEach((r, idx) => {
    const segments = 10 + idx * 4;
    for (let i = 0; i < segments; i++) {
      if (rand() < 0.28) continue;
      const baseAngle = (i / segments) * Math.PI * 2;
      const span = ((Math.PI * 2) / segments) * (0.35 + rand() * 0.5);
      ctx.strokeStyle =
        idx % 2 === 0
          ? `rgba(184, 255, 216, ${0.42 + rand() * 0.45})`
          : `rgba(22, 244, 128, ${0.35 + rand() * 0.4})`;
      ctx.lineWidth = idx === 1 ? 3.5 : 2;
      ctx.beginPath();
      ctx.arc(cx, cy, r, baseAngle, baseAngle + span);
      ctx.stroke();

      // Occasional radial connector tick between concentric rings
      if (idx < ringRadii.length - 1 && rand() < 0.45) {
        ctx.beginPath();
        ctx.moveTo(cx + Math.cos(baseAngle) * r, cy + Math.sin(baseAngle) * r);
        ctx.lineTo(
          cx + Math.cos(baseAngle) * ringRadii[idx + 1],
          cy + Math.sin(baseAngle) * ringRadii[idx + 1]
        );
        ctx.stroke();
      }
    }
  });

  // Fine perimeter micro-ticks
  ctx.strokeStyle = 'rgba(184, 255, 216, 0.52)';
  for (let i = 0; i < 120; i++) {
    if (rand() < 0.35) continue;
    const a = (i / 120) * Math.PI * 2;
    const r0 = 445;
    const r1 = i % 5 === 0 ? 482 : 464;
    ctx.lineWidth = i % 5 === 0 ? 2.2 : 1;
    ctx.beginPath();
    ctx.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0);
    ctx.lineTo(cx + Math.cos(a) * r1, cy + Math.sin(a) * r1);
    ctx.stroke();
  }

  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = maxAnisotropy;
  return tex;
}

/**
 * Generates stepped radial holographic circuit traces & junction endpoints
 * matching the green J.A.R.V.I.S. outer arc & spoke silhouette.
 */
function buildSteppedCircuitShell(
  baseRadius: number,
  arcCount: number,
  seedOffset: number
): {
  lineGeometry: THREE.BufferGeometry;
  nodeGeometry: THREE.BufferGeometry;
} {
  let s = 4242 + seedOffset * 179;
  const rand = () => {
    s = (s * 16807) % 2147483647;
    return (s - 1) / 2147483646;
  };

  const linePositions: number[] = [];
  const lineColors: number[] = [];
  const nodePositions: number[] = [];
  const nodeIntensity: number[] = [];

  const hot = new THREE.Color(0xb8ffd8);
  const green = new THREE.Color(0x16f480);
  const deep = new THREE.Color(0x055e33);
  const tmpColor = new THREE.Color();

  const pushSegment = (
    x1: number,
    y1: number,
    z1: number,
    x2: number,
    y2: number,
    z2: number,
    brightness: number
  ) => {
    linePositions.push(x1, y1, z1, x2, y2, z2);
    tmpColor.copy(deep).lerp(green, brightness).lerp(hot, Math.max(0, brightness - 0.65) * 1.4);
    lineColors.push(
      tmpColor.r,
      tmpColor.g,
      tmpColor.b,
      tmpColor.r,
      tmpColor.g,
      tmpColor.b
    );
  };

  for (let i = 0; i < arcCount; i++) {
    // Tilt each stepped circuit ribbon on a slightly different orbital latitude
    const tiltX = (rand() - 0.5) * 0.9;
    const tiltY = (rand() - 0.5) * 0.9;
    const euler = new THREE.Euler(tiltX, tiltY, 0);
    const quat = new THREE.Quaternion().setFromEuler(euler);

    const startAngle = rand() * Math.PI * 2;
    const steps = 2 + Math.floor(rand() * 3);
    let curAngle = startAngle;
    let curRadius = baseRadius + (rand() - 0.4) * 0.42;
    const brightness = 0.45 + rand() * 0.55;

    const toWorld = (r: number, a: number) =>
      new THREE.Vector3(Math.cos(a) * r, Math.sin(a) * r, 0).applyQuaternion(quat);

    let prevPt = toWorld(curRadius, curAngle);
    nodePositions.push(prevPt.x, prevPt.y, prevPt.z);
    nodeIntensity.push(0.65 + rand() * 0.35);

    for (let st = 0; st < steps; st++) {
      // 1. Concentric arc sweep
      const span = 0.22 + rand() * 0.55;
      const arcSegments = 14;
      for (let k = 1; k <= arcSegments; k++) {
        const a = curAngle + (k / arcSegments) * span;
        const nextPt = toWorld(curRadius, a);
        pushSegment(prevPt.x, prevPt.y, prevPt.z, nextPt.x, nextPt.y, nextPt.z, brightness);
        prevPt = nextPt;
      }
      curAngle += span;

      // Junction node at corner
      nodePositions.push(prevPt.x, prevPt.y, prevPt.z);
      nodeIntensity.push(0.75 + rand() * 0.25);

      // 2. Stepped radial bridge inward or outward
      if (st < steps - 1 || rand() < 0.72) {
        const stepDelta = (rand() < 0.55 ? 1 : -1) * (0.09 + rand() * 0.16);
        curRadius = Math.max(0.75, Math.min(2.34, curRadius + stepDelta));
        const steppedPt = toWorld(curRadius, curAngle);
        pushSegment(
          prevPt.x,
          prevPt.y,
          prevPt.z,
          steppedPt.x,
          steppedPt.y,
          steppedPt.z,
          Math.min(1, brightness + 0.15)
        );
        prevPt = steppedPt;
        nodePositions.push(prevPt.x, prevPt.y, prevPt.z);
        nodeIntensity.push(0.85);
      }
    }

    // Occasional radial spoke extending from inner matrix to outer arc
    if (rand() < 0.6) {
      const innerR = Math.max(0.45, curRadius - (0.35 + rand() * 0.5));
      const innerPt = toWorld(innerR, curAngle);
      const outerPt = toWorld(curRadius, curAngle);
      pushSegment(
        innerPt.x,
        innerPt.y,
        innerPt.z,
        outerPt.x,
        outerPt.y,
        outerPt.z,
        brightness * 0.85
      );
      nodePositions.push(innerPt.x, innerPt.y, innerPt.z);
      nodeIntensity.push(0.6);
    }
  }

  const lineGeometry = new THREE.BufferGeometry();
  lineGeometry.setAttribute(
    'position',
    new THREE.Float32BufferAttribute(linePositions, 3)
  );
  lineGeometry.setAttribute(
    'color',
    new THREE.Float32BufferAttribute(lineColors, 3)
  );

  const nodeGeometry = new THREE.BufferGeometry();
  nodeGeometry.setAttribute(
    'position',
    new THREE.Float32BufferAttribute(nodePositions, 3)
  );
  nodeGeometry.setAttribute(
    'aIntensity',
    new THREE.Float32BufferAttribute(nodeIntensity, 1)
  );

  return { lineGeometry, nodeGeometry };
}

export function mountThreeVoiceScene(
  container: HTMLElement,
  onContextLost?: () => void,
  onContextRestored?: () => void
): VoiceSceneController {
  const isSoftwareGl = detectSoftwareWebGL();
  const prefersReducedMotion = window.matchMedia(
    '(prefers-reduced-motion: reduce)'
  ).matches;

  const scene = new THREE.Scene();
  // Plain solid deep Doom dark-emerald void background (no scenery, floor, or props)
  scene.background = new THREE.Color(0x020805);

  const width = container.clientWidth || window.innerWidth;
  const height = container.clientHeight || window.innerHeight;

  const camera = new THREE.PerspectiveCamera(44, width / height, 0.1, 60);
  camera.position.copy(_defaultCamPos);

  const renderer = new THREE.WebGLRenderer({
    antialias: !isSoftwareGl,
    powerPreference: 'high-performance',
  });
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.12;
  renderer.setPixelRatio(
    isSoftwareGl ? 1 : Math.min(window.devicePixelRatio, 2)
  );
  renderer.setSize(width, height);
  renderer.shadowMap.enabled = false;
  renderer.domElement.style.display = 'block';
  renderer.domElement.style.width = '100%';
  renderer.domElement.style.height = '100%';
  container.appendChild(renderer.domElement);

  const handleContextLost = (e: Event) => {
    e.preventDefault();
    onContextLost?.();
  };
  const handleContextRestored = () => {
    onContextRestored?.();
  };
  renderer.domElement.addEventListener('webglcontextlost', handleContextLost);
  renderer.domElement.addEventListener(
    'webglcontextrestored',
    handleContextRestored
  );

  // GPU Bloom Post-Processing calibrated for crisp emerald J.A.R.V.I.S. arcs without center glare
  let composer: EffectComposer | null = null;
  let bloomPass: UnrealBloomPass | null = null;
  if (!isSoftwareGl) {
    composer = new EffectComposer(renderer);
    composer.addPass(new RenderPass(scene, camera));
    bloomPass = new UnrealBloomPass(
      new THREE.Vector2(width, height),
      0.5,
      0.44,
      0.34
    );
    composer.addPass(bloomPass);
    composer.addPass(new OutputPass());
  }

  // Smooth free orbit centered directly on the holographic sphere
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.copy(_defaultTarget);
  controls.enableDamping = !isSoftwareGl;
  controls.dampingFactor = 0.06;
  controls.enablePan = false;
  controls.minDistance = 3.2;
  controls.maxDistance = 9.0;
  controls.minPolarAngle = Math.PI * 0.1;
  controls.maxPolarAngle = Math.PI * 0.9;

  let resettingCamera = false;
  const handleControlStart = () => {
    resettingCamera = false;
  };
  controls.addEventListener('start', handleControlStart);

  // ------------------------------------------------------------------
  // Golden J.A.R.V.I.S. Holographic Neural Sphere Assembly (y = 0)
  // ------------------------------------------------------------------
  const jarvisGroup = new THREE.Group();
  scene.add(jarvisGroup);

  // 1. Subtle Low-Brightness Green Center Core & Delicate Gyro Rings
  const coreSphereGeo = new THREE.SphereGeometry(0.085, 24, 24);
  const coreSphereMat = new THREE.MeshBasicMaterial({
    color: STATE_PALETTES.idle.deep,
    transparent: true,
    opacity: 0.16,
    depthWrite: false,
  });
  const coreSphere = new THREE.Mesh(coreSphereGeo, coreSphereMat);
  jarvisGroup.add(coreSphere);

  const coreGlowTex = createCoreGlowTexture();
  const coreSpriteMat = new THREE.SpriteMaterial({
    map: coreGlowTex,
    color: STATE_PALETTES.idle.primary,
    transparent: true,
    opacity: 0.16,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  });
  const coreSprite = new THREE.Sprite(coreSpriteMat);
  coreSprite.scale.set(0.95, 0.95, 1);
  jarvisGroup.add(coreSprite);

  // Nested fine core gyro rings + gentle sweeping inner filament
  const coreRingsGroup = new THREE.Group();
  const coreRingConfigs = [
    { r: 0.25, tube: 0.0085, rx: 0.45, ry: 0.25, opacity: 0.34 },
    { r: 0.36, tube: 0.0075, rx: -0.75, ry: 0.5, opacity: 0.28 },
    { r: 0.52, tube: 0.0065, rx: 1.05, ry: -0.65, opacity: 0.24 },
  ];
  const coreRingMaterials: THREE.MeshBasicMaterial[] = [];
  const coreRingMeshes: THREE.Mesh[] = [];
  coreRingConfigs.forEach((cfg) => {
    const geo = new THREE.TorusGeometry(cfg.r, cfg.tube, 12, 80);
    const mat = new THREE.MeshBasicMaterial({
      color: STATE_PALETTES.idle.primary,
      transparent: true,
      opacity: cfg.opacity,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    const mesh = new THREE.Mesh(geo, mat);
    mesh.rotation.set(cfg.rx, cfg.ry, 0);
    coreRingMaterials.push(mat);
    coreRingMeshes.push(mesh);
    coreRingsGroup.add(mesh);
  });

  // Curved plasma filament arc swooping softly around the inner core
  const arcCurvePoints: THREE.Vector3[] = [];
  for (let i = 0; i <= 48; i++) {
    const t = (i / 48) * Math.PI * 1.45 - Math.PI * 0.2;
    const rad = 0.58 + Math.sin(t * 2.0) * 0.34;
    arcCurvePoints.push(
      new THREE.Vector3(
        Math.cos(t) * rad,
        Math.sin(t * 1.35) * 0.42,
        Math.sin(t) * rad
      )
    );
  }
  const filamentCurve = new THREE.CatmullRomCurve3(arcCurvePoints);
  const filamentGeo = new THREE.TubeGeometry(filamentCurve, 64, 0.01, 8, false);
  const filamentMat = new THREE.MeshBasicMaterial({
    color: STATE_PALETTES.idle.primary,
    transparent: true,
    opacity: 0.34,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  });
  const filamentMesh = new THREE.Mesh(filamentGeo, filamentMat);
  coreRingsGroup.add(filamentMesh);
  jarvisGroup.add(coreRingsGroup);

  // 2. Multi-Shell Swirling Golden Particle Cloud (GPU ShaderMaterial)
  const PARTICLE_COUNT = isSoftwareGl ? 2200 : 5400;
  const pPositions = new Float32Array(PARTICLE_COUNT * 3);
  const pParams = new Float32Array(PARTICLE_COUNT * 4); // radius, theta, phi, speed
  const pVisual = new Float32Array(PARTICLE_COUNT * 3); // size, colorMix, seed

  let pSeed = 9001;
  const pRand = () => {
    pSeed = (pSeed * 16807) % 2147483647;
    return (pSeed - 1) / 2147483646;
  };

  for (let i = 0; i < PARTICLE_COUNT; i++) {
    const bandRoll = pRand();
    let r: number;
    let phi: number;
    let colorMix: number;

    if (bandRoll < 0.14) {
      // Sparse, subdued inner green particle ring so center remains calm & unblown
      r = 0.48 + Math.pow(pRand(), 0.75) * 0.44;
      phi = Math.acos(2 * pRand() - 1) - Math.PI / 2;
      colorMix = 0.14 + pRand() * 0.26;
    } else if (bandRoll < 0.76) {
      // Primary spherical filament shell with tilted orbital clustering
      r = 1.02 + (pRand() - 0.5) * 0.36;
      const concentrate = pRand() < 0.65;
      phi = concentrate
        ? (pRand() - 0.5) * 0.78
        : Math.acos(2 * pRand() - 1) - Math.PI / 2;
      colorMix = 0.36 + pRand() * 0.54;
    } else {
      // Outer glowing halo sparks
      r = 1.48 + Math.pow(pRand(), 0.8) * 0.72;
      phi = Math.acos(2 * pRand() - 1) - Math.PI / 2;
      colorMix = 0.14 + pRand() * 0.56;
    }

    const theta = pRand() * Math.PI * 2;
    const speed = (0.14 + pRand() * 0.32) * (pRand() < 0.15 ? -1 : 1);
    const size = bandRoll < 0.14 ? 2.6 + pRand() * 2.8 : 4.4 + pRand() * 8.4;

    pPositions[i * 3] = r * Math.cos(phi) * Math.cos(theta);
    pPositions[i * 3 + 1] = r * Math.sin(phi);
    pPositions[i * 3 + 2] = r * Math.cos(phi) * Math.sin(theta);

    pParams[i * 4] = r;
    pParams[i * 4 + 1] = theta;
    pParams[i * 4 + 2] = phi;
    pParams[i * 4 + 3] = speed;

    pVisual[i * 3] = size;
    pVisual[i * 3 + 1] = colorMix;
    pVisual[i * 3 + 2] = pRand() * 6.283;
  }

  const particleGeo = new THREE.BufferGeometry();
  particleGeo.setAttribute('position', new THREE.BufferAttribute(pPositions, 3));
  particleGeo.setAttribute('aParam', new THREE.BufferAttribute(pParams, 4));
  particleGeo.setAttribute('aVisual', new THREE.BufferAttribute(pVisual, 3));

  const particleUniforms = {
    uTime: { value: 0 },
    uEnergy: { value: 0 },
    uSpin: { value: 1 },
    uPixelRatio: { value: isSoftwareGl ? 1 : Math.min(window.devicePixelRatio, 2) },
    uHotColor: { value: new THREE.Color(STATE_PALETTES.idle.hot) },
    uPrimaryColor: { value: new THREE.Color(STATE_PALETTES.idle.primary) },
    uDeepColor: { value: new THREE.Color(STATE_PALETTES.idle.deep) },
  };

  const particleMat = new THREE.ShaderMaterial({
    uniforms: particleUniforms,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: `
      attribute vec4 aParam;
      attribute vec3 aVisual;

      uniform float uTime;
      uniform float uEnergy;
      uniform float uSpin;
      uniform float uPixelRatio;

      varying float vMix;
      varying float vTwinkle;

      void main() {
        float baseR = aParam.x;
        float theta0 = aParam.y;
        float phi0 = aParam.z;
        float speed = aParam.w;

        float seed = aVisual.z;
        float theta = theta0 + uTime * speed * uSpin;
        float harmonicWave = sin(phi0 * 6.0 + theta * 3.0 - uTime * 2.4) * 0.5
                           + cos(theta * 5.0 + uTime * 1.9) * 0.5;
        float radialPulse = baseR * (1.0 + uEnergy * 0.14) + harmonicWave * (0.025 + uEnergy * 0.16);
        float phi = phi0 + sin(uTime * 0.8 + seed) * (0.03 + uEnergy * 0.08);

        float cosPhi = cos(phi);
        vec3 pos = vec3(
          radialPulse * cosPhi * cos(theta),
          radialPulse * sin(phi),
          radialPulse * cosPhi * sin(theta)
        );

        vec4 mvPosition = modelViewMatrix * vec4(pos, 1.0);
        gl_Position = projectionMatrix * mvPosition;

        float pulseSize = 1.0 + 0.28 * sin(uTime * 3.0 + seed) + uEnergy * 0.55;
        gl_PointSize = clamp(aVisual.x * pulseSize * uPixelRatio * (4.6 / max(1.0, -mvPosition.z)), 1.5, 26.0);

        vMix = clamp(aVisual.y + uEnergy * 0.25, 0.0, 1.0);
        vTwinkle = 0.55 + 0.45 * sin(uTime * 2.6 + seed * 2.0);
      }
    `,
    fragmentShader: `
      uniform vec3 uHotColor;
      uniform vec3 uPrimaryColor;
      uniform vec3 uDeepColor;

      varying float vMix;
      varying float vTwinkle;

      void main() {
        vec2 uv = gl_PointCoord - vec2(0.5);
        float d = length(uv) * 2.0;
        if (d > 1.0) discard;

        float coreGlow = exp(-d * d * 7.5);
        float outerHalo = pow(1.0 - d, 2.2) * 0.55;
        float alpha = (coreGlow + outerHalo) * vTwinkle;

        vec3 col = mix(uDeepColor, uPrimaryColor, smoothstep(0.0, 0.55, vMix));
        col = mix(col, uHotColor, smoothstep(0.55, 1.0, vMix) + coreGlow * 0.35);

        gl_FragColor = vec4(col, alpha);
      }
    `,
  });
  const particlePoints = new THREE.Points(particleGeo, particleMat);
  particlePoints.frustumCulled = false;
  jarvisGroup.add(particlePoints);

  // 3. Three Stepped Radial Circuit Shells & Glowing Junction Sparks
  const circuitShellConfigs = [
    { radius: 1.25, arcs: 28, rot: [0.28, 0.12, 0.05] as const },
    { radius: 1.62, arcs: 36, rot: [-0.42, 0.55, -0.22] as const },
    { radius: 1.94, arcs: 42, rot: [0.78, -0.45, 0.38] as const },
  ];

  const circuitGroups: THREE.Group[] = [];
  const circuitLineMats: THREE.LineBasicMaterial[] = [];
  const circuitNodeUniforms = {
    uTime: { value: 0 },
    uEnergy: { value: 0 },
    uPixelRatio: { value: isSoftwareGl ? 1 : Math.min(window.devicePixelRatio, 2) },
    uColor: { value: new THREE.Color(STATE_PALETTES.idle.hot) },
  };

  const circuitNodeMat = new THREE.ShaderMaterial({
    uniforms: circuitNodeUniforms,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: `
      attribute float aIntensity;
      uniform float uTime;
      uniform float uEnergy;
      uniform float uPixelRatio;
      varying float vAlpha;
      void main() {
        vec4 mvPosition = modelViewMatrix * vec4(position, 1.0);
        gl_Position = projectionMatrix * mvPosition;
        float blink = 0.72 + 0.28 * sin(uTime * 3.5 + position.x * 8.0 + position.y * 6.0);
        gl_PointSize = clamp((5.5 + uEnergy * 4.5) * aIntensity * uPixelRatio * (4.5 / max(1.0, -mvPosition.z)), 2.0, 16.0);
        vAlpha = clamp(aIntensity * blink * (0.78 + uEnergy * 0.4), 0.0, 1.0);
      }
    `,
    fragmentShader: `
      uniform vec3 uColor;
      varying float vAlpha;
      void main() {
        vec2 uv = gl_PointCoord - vec2(0.5);
        float d = length(uv) * 2.0;
        if (d > 1.0) discard;
        float glow = exp(-d * d * 6.0);
        gl_FragColor = vec4(uColor, glow * vAlpha);
      }
    `,
  });

  circuitShellConfigs.forEach((cfg, idx) => {
    const shellGroup = new THREE.Group();
    const { lineGeometry, nodeGeometry } = buildSteppedCircuitShell(
      cfg.radius,
      cfg.arcs,
      idx + 1
    );

    const lineMat = new THREE.LineBasicMaterial({
      color: 0xffffff,
      vertexColors: true,
      transparent: true,
      opacity: idx === 0 ? 0.84 : idx === 1 ? 0.76 : 0.68,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });

    const lines = new THREE.LineSegments(lineGeometry, lineMat);
    const nodes = new THREE.Points(nodeGeometry, circuitNodeMat);
    shellGroup.add(lines);
    shellGroup.add(nodes);
    shellGroup.rotation.set(cfg.rot[0], cfg.rot[1], cfg.rot[2]);

    circuitLineMats.push(lineMat);
    circuitGroups.push(shellGroup);
    jarvisGroup.add(shellGroup);
  });

  // 4. Thin Segmented Holographic Golden Arc Rings
  const maxAniso = renderer.capabilities.getMaxAnisotropy();
  const arcTexA = createGoldenArcRingTexture(maxAniso, 1);
  const arcTexB = createGoldenArcRingTexture(maxAniso, 2);

  const arcRings: { mesh: THREE.Mesh; mat: THREE.MeshBasicMaterial }[] = [];
  const arcConfigs = [
    { inner: 0.85, outer: 1.38, tex: arcTexA, opacity: 0.78, rot: [0.65, 0.25, 0.1] },
    { inner: 1.32, outer: 1.88, tex: arcTexB, opacity: 0.62, rot: [-0.55, -0.3, 0.4] },
    { inner: 1.72, outer: 2.28, tex: arcTexA, opacity: 0.48, rot: [0.18, 0.72, -0.25] },
  ];

  arcConfigs.forEach((cfg) => {
    const geo = new THREE.RingGeometry(cfg.inner, cfg.outer, 96);
    const mat = new THREE.MeshBasicMaterial({
      map: cfg.tex,
      color: STATE_PALETTES.idle.primary,
      transparent: true,
      opacity: cfg.opacity,
      side: THREE.DoubleSide,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    });
    const mesh = new THREE.Mesh(geo, mat);
    mesh.rotation.set(cfg.rot[0], cfg.rot[1], cfg.rot[2]);
    arcRings.push({ mesh, mat });
    jarvisGroup.add(mesh);
  });

  // Pre-warm shaders once on hardware GPUs
  if (!isSoftwareGl) {
    renderer.compile(scene, camera);
  }

  // Mutable live state
  let currentStatus: AssistantStatus = 'idle';
  let getLevelsFn: () => { input: number; output: number } = () => ({
    input: 0,
    output: 0,
  });
  let smoothEnergy = 0;
  let smoothSpin = 0.55;
  let elapsed = 0;
  let lastTime = performance.now();
  let frameId = 0;
  let disposed = false;

  const afterDraw = (cb: () => void) => {
    const gl = renderer.getContext() as WebGL2RenderingContext;
    if (!gl || typeof gl.fenceSync !== 'function') {
      frameId = window.setTimeout(cb, 80);
      return;
    }
    const sync = gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0);
    gl.flush();
    const poll = () => {
      if (disposed) {
        if (sync) gl.deleteSync(sync);
        return;
      }
      const state = sync && gl.getSyncParameter(sync, gl.SYNC_STATUS);
      if (state === gl.UNSIGNALED) {
        frameId = window.setTimeout(poll, 5);
      } else {
        if (sync) gl.deleteSync(sync);
        frameId = window.setTimeout(cb, 80);
      }
    };
    frameId = window.setTimeout(poll, 5);
  };

  const tick = () => {
    if (disposed) return;

    const now = performance.now();
    const dt = Math.min((now - lastTime) / 1000, 0.1);
    lastTime = now;
    if (!prefersReducedMotion) {
      elapsed += dt;
    }

    const { input, output } = getLevelsFn();
    const targetEnergy =
      currentStatus === 'speaking'
        ? Math.max(0.28, output)
        : currentStatus === 'listening'
        ? Math.max(0.14, input)
        : currentStatus === 'thinking'
        ? 0.42
        : currentStatus === 'connecting'
        ? 0.25
        : 0.05;

    smoothEnergy = THREE.MathUtils.damp(smoothEnergy, targetEnergy, 8, dt);

    const targetSpin =
      currentStatus === 'thinking'
        ? 1.95
        : currentStatus === 'speaking'
        ? 1.15 + smoothEnergy * 1.4
        : currentStatus === 'listening'
        ? 0.78 + smoothEnergy * 0.85
        : currentStatus === 'error'
        ? 0.25
        : 0.52;
    smoothSpin = THREE.MathUtils.damp(smoothSpin, targetSpin, 4.5, dt);

    particleUniforms.uTime.value = elapsed;
    particleUniforms.uEnergy.value = smoothEnergy;
    particleUniforms.uSpin.value = 0.65 + smoothSpin * 0.45;
    circuitNodeUniforms.uTime.value = elapsed;
    circuitNodeUniforms.uEnergy.value = smoothEnergy;

    // Smooth palette blending across core, particles, arcs, and circuit nodes
    const palette = STATE_PALETTES[currentStatus];
    _targetHot.setHex(palette.hot);
    _targetPrimary.setHex(palette.primary);
    _targetDeep.setHex(palette.deep);
    const colorLambda = Math.min(1, 1 - Math.exp(-6 * dt));

    particleUniforms.uHotColor.value.lerp(_targetHot, colorLambda);
    particleUniforms.uPrimaryColor.value.lerp(_targetPrimary, colorLambda);
    particleUniforms.uDeepColor.value.lerp(_targetDeep, colorLambda);
    circuitNodeUniforms.uColor.value.lerp(_targetHot, colorLambda);

    coreSphereMat.color.lerp(_targetDeep, colorLambda);
    coreSpriteMat.color.lerp(_targetPrimary, colorLambda);
    filamentMat.color.lerp(_targetPrimary, colorLambda);
    coreRingMaterials.forEach((mat) => mat.color.lerp(_targetPrimary, colorLambda));
    arcRings.forEach(({ mat }) => mat.color.lerp(_targetPrimary, colorLambda));
    circuitLineMats.forEach((mat) => mat.color.lerp(_targetPrimary, colorLambda));

    // Gentle center breathing while outer emerald circuits & arc rings stay crisp
    const coreScale = 1.0 + smoothEnergy * 0.18;
    coreSphere.scale.setScalar(coreScale);
    coreSprite.scale.setScalar(0.92 + smoothEnergy * 0.26);

    const sphereBreath = 1.0 + smoothEnergy * 0.09;
    jarvisGroup.scale.setScalar(
      THREE.MathUtils.damp(jarvisGroup.scale.x, sphereBreath, 7, dt)
    );

    if (bloomPass) {
      bloomPass.strength = THREE.MathUtils.damp(
        bloomPass.strength,
        0.48 + smoothEnergy * 0.24,
        6,
        dt
      );
    }

    // Continuous counter-rotation of core rings, stepped circuit shells & holographic arcs
    if (!prefersReducedMotion) {
      jarvisGroup.position.y = Math.sin(elapsed * 1.15) * 0.04;

      coreRingsGroup.rotation.y += dt * smoothSpin * 0.72;
      coreRingsGroup.rotation.x += dt * smoothSpin * 0.34;
      coreRingMeshes[0].rotation.z += dt * smoothSpin * 0.9;
      coreRingMeshes[1].rotation.x -= dt * smoothSpin * 0.65;
      coreRingMeshes[2].rotation.y += dt * smoothSpin * 0.5;

      circuitGroups[0].rotation.y += dt * smoothSpin * 0.32;
      circuitGroups[0].rotation.z += dt * smoothSpin * 0.14;

      circuitGroups[1].rotation.y -= dt * smoothSpin * 0.24;
      circuitGroups[1].rotation.x += dt * smoothSpin * 0.16;

      circuitGroups[2].rotation.z -= dt * smoothSpin * 0.19;
      circuitGroups[2].rotation.y += dt * smoothSpin * 0.12;

      arcRings[0].mesh.rotation.z += dt * smoothSpin * 0.42;
      arcRings[1].mesh.rotation.z -= dt * smoothSpin * 0.31;
      arcRings[2].mesh.rotation.z += dt * smoothSpin * 0.22;
    }

    // Smooth camera reset preset
    if (resettingCamera) {
      camera.position.x = THREE.MathUtils.damp(
        camera.position.x,
        _defaultCamPos.x,
        6,
        dt
      );
      camera.position.y = THREE.MathUtils.damp(
        camera.position.y,
        _defaultCamPos.y,
        6,
        dt
      );
      camera.position.z = THREE.MathUtils.damp(
        camera.position.z,
        _defaultCamPos.z,
        6,
        dt
      );
      controls.target.x = THREE.MathUtils.damp(
        controls.target.x,
        _defaultTarget.x,
        6,
        dt
      );
      controls.target.y = THREE.MathUtils.damp(
        controls.target.y,
        _defaultTarget.y,
        6,
        dt
      );
      controls.target.z = THREE.MathUtils.damp(
        controls.target.z,
        _defaultTarget.z,
        6,
        dt
      );
      if (
        _vec3.copy(camera.position).distanceTo(_defaultCamPos) < 0.02 &&
        _pos.copy(controls.target).distanceTo(_defaultTarget) < 0.02
      ) {
        resettingCamera = false;
      }
    }

    controls.update();

    if (composer) {
      composer.render();
    } else {
      renderer.render(scene, camera);
    }

    if (isSoftwareGl) {
      afterDraw(tick);
    } else {
      frameId = requestAnimationFrame(tick);
    }
  };

  if (isSoftwareGl) {
    afterDraw(tick);
  } else {
    frameId = requestAnimationFrame(tick);
  }

  const handleResize = () => {
    const w = container.clientWidth || window.innerWidth;
    const h = container.clientHeight || window.innerHeight;
    const pr = isSoftwareGl ? 1 : Math.min(window.devicePixelRatio, 2);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    renderer.setSize(w, h);
    renderer.setPixelRatio(pr);
    particleUniforms.uPixelRatio.value = pr;
    circuitNodeUniforms.uPixelRatio.value = pr;
    if (composer) {
      composer.setSize(w, h);
    }
    if (bloomPass) {
      bloomPass.resolution.set(w, h);
    }
  };
  window.addEventListener('resize', handleResize);

  return {
    setStatus: (status: AssistantStatus) => {
      currentStatus = status;
    },
    setLevelGetter: (fn: () => { input: number; output: number }) => {
      getLevelsFn = fn;
    },
    resetCamera: () => {
      resettingCamera = true;
    },
    dispose: () => {
      disposed = true;
      cancelAnimationFrame(frameId);
      clearTimeout(frameId);
      window.removeEventListener('resize', handleResize);
      controls.removeEventListener('start', handleControlStart);
      controls.dispose();
      renderer.domElement.removeEventListener(
        'webglcontextlost',
        handleContextLost
      );
      renderer.domElement.removeEventListener(
        'webglcontextrestored',
        handleContextRestored
      );

      scene.traverse((obj) => {
        const anyObj = obj as THREE.Mesh | THREE.Points | THREE.LineSegments | THREE.Sprite;
        if ('geometry' in anyObj && anyObj.geometry) {
          anyObj.geometry.dispose();
        }
        if ('material' in anyObj && anyObj.material) {
          if (Array.isArray(anyObj.material)) {
            anyObj.material.forEach((m) => m.dispose());
          } else {
            anyObj.material.dispose();
          }
        }
      });

      coreGlowTex.dispose();
      arcTexA.dispose();
      arcTexB.dispose();
      composer?.dispose();
      renderer.dispose();
      if (renderer.domElement.parentElement === container) {
        container.removeChild(renderer.domElement);
      }
    },
  };
}
