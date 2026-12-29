import { useEffect, useRef } from 'react';
import styles from './JarvisMeshOrb.module.css';

export type OrbSceneMode = 'assembling' | 'bonding' | 'charging' | 'permissions' | 'ready';

export interface JarvisMeshOrbProps {
  mode: OrbSceneMode;
  /** Progress from 0 to 100 (controls vertex assembly & core charge). */
  progress?: number;
  /** Number of granted macOS permissions (0..3) for orbital trust rings. */
  grantedCount?: number;
  /** Square logical size in CSS pixels. */
  size?: number;
  label?: string;
}

interface Vec3 {
  x: number;
  y: number;
  z: number;
}

interface MeshGeometry {
  vertices: Vec3[];
  scatterOffsets: Vec3[];
  edges: Array<[number, number]>;
}

function normalize(v: Vec3): Vec3 {
  const len = Math.hypot(v.x, v.y, v.z) || 1;
  return { x: v.x / len, y: v.y / len, z: v.z / len };
}

function buildGeodesicMesh(): MeshGeometry {
  const phi = (1 + Math.sqrt(5)) * 0.5;
  const verts: Vec3[] = [
    { x: -1, y: phi, z: 0 },
    { x: 1, y: phi, z: 0 },
    { x: -1, y: -phi, z: 0 },
    { x: 1, y: -phi, z: 0 },
    { x: 0, y: -1, z: phi },
    { x: 0, y: 1, z: phi },
    { x: 0, y: -1, z: -phi },
    { x: 0, y: 1, z: -phi },
    { x: phi, y: 0, z: -1 },
    { x: phi, y: 0, z: 1 },
    { x: -phi, y: 0, z: -1 },
    { x: -phi, y: 0, z: 1 },
  ].map(normalize);

  const faces: Array<[number, number, number]> = [
    [0, 11, 5],
    [0, 5, 1],
    [0, 1, 7],
    [0, 7, 10],
    [0, 10, 11],
    [1, 5, 9],
    [5, 11, 4],
    [11, 10, 2],
    [10, 7, 6],
    [7, 1, 8],
    [3, 9, 4],
    [3, 4, 2],
    [3, 2, 6],
    [3, 6, 8],
    [3, 8, 9],
    [4, 9, 5],
    [2, 4, 11],
    [6, 2, 10],
    [8, 6, 7],
    [9, 8, 1],
  ];

  const midCache = new Map<string, number>();
  function midpoint(a: number, b: number): number {
    const key = a < b ? `${a}:${b}` : `${b}:${a}`;
    const existing = midCache.get(key);
    if (existing !== undefined) return existing;
    const va = verts[a];
    const vb = verts[b];
    if (!va || !vb) return 0;
    const idx = verts.length;
    verts.push(
      normalize({ x: (va.x + vb.x) * 0.5, y: (va.y + vb.y) * 0.5, z: (va.z + vb.z) * 0.5 }),
    );
    midCache.set(key, idx);
    return idx;
  }

  const edgeSet = new Set<string>();
  const edges: Array<[number, number]> = [];
  function addEdge(a: number, b: number): void {
    const lo = Math.min(a, b);
    const hi = Math.max(a, b);
    const key = `${lo}:${hi}`;
    if (!edgeSet.has(key)) {
      edgeSet.add(key);
      edges.push([lo, hi]);
    }
  }

  for (const [a, b, c] of faces) {
    const ab = midpoint(a, b);
    const bc = midpoint(b, c);
    const ca = midpoint(c, a);
    const sub: Array<[number, number, number]> = [
      [a, ab, ca],
      [b, bc, ab],
      [c, ca, bc],
      [ab, bc, ca],
    ];
    for (const [f0, f1, f2] of sub) {
      addEdge(f0, f1);
      addEdge(f1, f2);
      addEdge(f2, f0);
    }
  }

  // Deterministic radial scatter offsets for the Scene 1 assembly choreography.
  const scatterOffsets = verts.map((v, i) => {
    const spread = 0.65 + ((i * 37) % 19) * 0.04;
    return {
      x: v.x * spread + Math.sin(i * 1.9) * 0.32,
      y: v.y * spread + Math.cos(i * 2.3) * 0.32,
      z: v.z * spread + Math.sin(i * 0.7) * 0.25,
    };
  });

  return { vertices: verts, scatterOffsets, edges };
}

const MESH = buildGeodesicMesh();

function rotate3D(v: Vec3, rx: number, ry: number, rz: number): Vec3 {
  const cy = Math.cos(ry);
  const sy = Math.sin(ry);
  const x1 = v.x * cy + v.z * sy;
  const z1 = -v.x * sy + v.z * cy;

  const cx = Math.cos(rx);
  const sx = Math.sin(rx);
  const y2 = v.y * cx - z1 * sx;
  const z2 = v.y * sx + z1 * cx;

  const cz = Math.cos(rz);
  const sz = Math.sin(rz);
  return {
    x: x1 * cz - y2 * sz,
    y: x1 * sz + y2 * cz,
    z: z2,
  };
}

interface Palette {
  primary: string;
  secondary: string;
  accent: string;
  core: string;
}

function paletteForMode(mode: OrbSceneMode): Palette {
  switch (mode) {
    case 'assembling':
      return {
        primary: '56, 189, 248',
        secondary: '129, 140, 248',
        accent: '201, 66, 48',
        core: '14, 165, 233',
      };
    case 'bonding':
      return {
        primary: '56, 189, 248',
        secondary: '226, 90, 68',
        accent: '47, 75, 124',
        core: '201, 66, 48',
      };
    case 'charging':
      return {
        primary: '139, 92, 246',
        secondary: '56, 189, 248',
        accent: '224, 146, 46',
        core: '124, 58, 237',
      };
    case 'permissions':
      return {
        primary: '63, 157, 107',
        secondary: '56, 189, 248',
        accent: '47, 75, 124',
        core: '16, 185, 129',
      };
    case 'ready':
      return {
        primary: '56, 189, 248',
        secondary: '63, 157, 107',
        accent: '201, 66, 48',
        core: '56, 189, 248',
      };
  }
}

export function JarvisMeshOrb({
  mode,
  progress = 100,
  grantedCount = 0,
  size = 168,
  label = 'Jarvis mesh orb',
}: JarvisMeshOrbProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    let ctx: CanvasRenderingContext2D | null = null;
    try {
      ctx = canvas.getContext('2d');
    } catch {
      ctx = null;
    }
    if (!ctx) return;
    const context = ctx;

    const dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.round(size * dpr);
    canvas.height = Math.round(size * dpr);

    const reducedMotion =
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    let rafId = 0;
    let phase = 0.6;
    let lastTs = performance.now();

    const drawFrame = (now: number) => {
      const dt = Math.min(0.05, Math.max(0.004, (now - lastTs) / 1000));
      lastTs = now;
      const spin = mode === 'charging' ? 1.15 : mode === 'assembling' ? 0.95 : 0.65;
      if (!reducedMotion) {
        phase += dt * spin;
      }

      context.save();
      context.setTransform(dpr, 0, 0, dpr, 0, 0);
      context.clearRect(0, 0, size, size);

      const cx = size * 0.5;
      const cy = size * 0.5;
      const baseR = size * 0.31;
      const clampedProgress = Math.max(0, Math.min(100, progress)) / 100;
      const scatter = mode === 'assembling' ? (1 - clampedProgress) * 0.9 : 0;
      const pal = paletteForMode(mode);

      // 1. Liquid glass refraction aura
      const aura = context.createRadialGradient(cx, cy, baseR * 0.1, cx, cy, baseR * 1.48);
      aura.addColorStop(0, `rgba(${pal.core}, ${0.22 + clampedProgress * 0.2})`);
      aura.addColorStop(0.55, `rgba(${pal.primary}, 0.12)`);
      aura.addColorStop(1, 'rgba(0, 0, 0, 0)');
      context.fillStyle = aura;
      context.beginPath();
      context.arc(cx, cy, baseR * 1.48, 0, Math.PI * 2);
      context.fill();

      // 2. Inner glass sphere core
      const lightX = cx - baseR * 0.28 + Math.cos(phase * 0.8) * baseR * 0.08;
      const lightY = cy - baseR * 0.28 + Math.sin(phase * 0.7) * baseR * 0.08;
      const coreGrad = context.createRadialGradient(
        lightX,
        lightY,
        baseR * 0.06,
        cx,
        cy,
        baseR * 1.05,
      );
      coreGrad.addColorStop(0, 'rgba(255, 255, 255, 0.42)');
      coreGrad.addColorStop(0.32, `rgba(${pal.primary}, ${0.22 + clampedProgress * 0.24})`);
      coreGrad.addColorStop(0.72, `rgba(${pal.secondary}, 0.2)`);
      coreGrad.addColorStop(1, 'rgba(22, 21, 26, 0.58)');
      context.fillStyle = coreGrad;
      context.beginPath();
      context.arc(cx, cy, baseR * (1 - scatter * 0.18), 0, Math.PI * 2);
      context.fill();

      // 3. Concentric orbital trust rings (permissions & ready states)
      const ringCount =
        mode === 'permissions' ? Math.max(1, grantedCount) : mode === 'ready' ? 2 : 1;
      for (let i = 0; i < ringCount; i++) {
        context.save();
        context.translate(cx, cy);
        context.rotate(phase * (0.28 + i * 0.14) * (i % 2 === 0 ? 1 : -1) + i * 1.1);
        context.scale(1, 0.36 + i * 0.12);
        context.beginPath();
        context.arc(0, 0, baseR * (1.22 + i * 0.12), 0, Math.PI * 2);
        context.strokeStyle =
          i < grantedCount
            ? 'rgba(63, 157, 107, 0.65)'
            : `rgba(${pal.primary}, ${0.26 + i * 0.08})`;
        context.lineWidth = 1.1;
        context.stroke();
        context.restore();
      }

      // 4. Project 3D geodesic vertices
      const rx = phase * 0.42;
      const ry = phase * 0.72;
      const rz = Math.sin(phase * 0.35) * 0.24;
      const cam = 3.1;
      const projected = MESH.vertices.map((v, idx) => {
        const off = MESH.scatterOffsets[idx] ?? { x: 0, y: 0, z: 0 };
        const pulse = 1 + 0.035 * Math.sin(phase * 2.1 + idx * 0.6);
        const pos = {
          x: v.x * pulse + off.x * scatter,
          y: v.y * pulse + off.y * scatter,
          z: v.z * pulse + off.z * scatter,
        };
        const r = rotate3D(pos, rx, ry, rz);
        const persp = cam / (cam - r.z);
        return {
          x: cx + r.x * baseR * 0.94 * persp * 0.76,
          y: cy + r.y * baseR * 0.94 * persp * 0.76,
          z: r.z,
        };
      });

      // 5. Depth-sorted geodesic wireframe lattice
      context.lineCap = 'round';
      for (const [a, b] of MESH.edges) {
        const pa = projected[a];
        const pb = projected[b];
        if (!pa || !pb) continue;
        const depthT = Math.max(0, Math.min(1, ((pa.z + pb.z) * 0.5 + 1) * 0.5));
        const rgb = depthT > 0.58 ? pal.secondary : pal.primary;
        const alpha = (0.1 + depthT * 0.72) * (1 - scatter * 0.45);
        context.strokeStyle = `rgba(${rgb}, ${alpha.toFixed(3)})`;
        context.lineWidth = 0.55 + depthT * 0.95;
        context.beginPath();
        context.moveTo(pa.x, pa.y);
        context.lineTo(pb.x, pb.y);
        context.stroke();
      }

      // 6. Luminous front-hemisphere mesh nodes
      for (const pt of projected) {
        if (pt.z < -0.15) continue;
        const depthT = Math.max(0, Math.min(1, (pt.z + 0.15) / 1.15));
        const nodeR = 1.0 + depthT * 1.65;
        context.fillStyle = `rgba(255, 255, 255, ${(0.32 + depthT * 0.65).toFixed(3)})`;
        context.beginPath();
        context.arc(pt.x, pt.y, nodeR, 0, Math.PI * 2);
        context.fill();
      }

      // 7. Outer Liquid Glass Fresnel rim highlight
      context.strokeStyle = 'rgba(255, 255, 255, 0.52)';
      context.lineWidth = 1.25;
      context.beginPath();
      context.arc(cx, cy, baseR * (1 - scatter * 0.18), 0, Math.PI * 2);
      context.stroke();

      context.restore();

      if (!reducedMotion) {
        rafId = window.requestAnimationFrame(drawFrame);
      }
    };

    rafId = window.requestAnimationFrame(drawFrame);
    return () => {
      if (rafId) window.cancelAnimationFrame(rafId);
    };
  }, [mode, progress, grantedCount, size]);

  return (
    <div className={styles.wrap} style={{ width: `${size}px`, height: `${size}px` }}>
      <canvas ref={canvasRef} className={styles.canvas} role="img" aria-label={label} />
    </div>
  );
}
