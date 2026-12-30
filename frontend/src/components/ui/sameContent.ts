/**
 * Compare the props of a `memo` component by content, for props that are plain data.
 *
 * A parser returns new objects each time. This tells the parts that are still the same from the
 * part that changed, so a long text that grows at its end costs only its last part.
 */
export function hasSameContent(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (!isObject(a) || !isObject(b)) return false;
  const keys = Object.keys(a);
  return (
    keys.length === Object.keys(b).length && keys.every((key) => hasSameContent(a[key], b[key]))
  );
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}
