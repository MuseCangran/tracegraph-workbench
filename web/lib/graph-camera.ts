export type GraphCamera = { x: number; y: number; scale: number };
export type ViewportSize = { w: number; h: number };
export type GraphBounds = { x: number; y: number; w: number; h: number };

export function fitGraphCamera(bounds: GraphBounds, size: ViewportSize): GraphCamera {
  const scale = Math.min(Math.max(1, size.w - 60) / bounds.w, Math.max(1, size.h - 80) / bounds.h);
  return { x: size.w / 2 - bounds.x * scale, y: size.h / 2 - bounds.y * scale, scale };
}

export function resizeGraphCamera(camera: GraphCamera, previous: ViewportSize | null, next: ViewportSize, bounds: GraphBounds): GraphCamera {
  if (next.w <= 0 || next.h <= 0) return camera;
  if (!previous) return fitGraphCamera(bounds, next);
  if (previous.w === next.w && previous.h === next.h) return camera;
  // Preserve the world coordinate at the viewport center and the user's zoom.
  return { ...camera, x: camera.x + (next.w - previous.w) / 2, y: camera.y + (next.h - previous.h) / 2 };
}

// Zoom the SVG's world coordinates, keeping its raster surface at viewport size.
export function vectorViewBox(bounds: GraphBounds, view: GraphCamera & ViewportSize): string {
  const fit = Math.min(view.w / bounds.w, view.h / bounds.h);
  const units = 1 / (fit * view.scale);
  const w = view.w * units, h = view.h * units;
  const x = bounds.x + bounds.w / 2 - view.x * units - w / 2;
  const y = bounds.y + bounds.h / 2 - view.y * units - h / 2;
  return [x, y, w, h].join(' ');
}
