/** "1 needs you", "2 need you": how the activity controls count decisions waiting. */
export function needsYou(count: number): string {
  return `${count} ${count === 1 ? 'needs' : 'need'} you`;
}
