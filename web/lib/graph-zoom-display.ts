// Category navigation fades out as the user zooms into individual entities.
export function categoryOpacity(scale: number, fitScale: number) {
  const zoom = scale / Math.max(fitScale, Number.EPSILON);
  return Math.max(0, Math.min(1, 3 - zoom));
}

// Hover/selection must never affect node geometry or hit-test size.
export function nodeScreenRadius(node: { radius: number; hub: boolean }, scale: number) {
  return Math.max(node.hub ? 26 : 2, node.radius * scale);
}
