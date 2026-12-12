export function staffdeckRuntimeText(text: string): string {
  if (/engine initialize failed|runtime stdout closed/i.test(text)) {
    return 'The StaffDeck execution service could not start. Restart StaffDeck and try again. If it persists, update your installation.';
  }
  return text
    .replace(/DSH\s+Computer\s+Use/gi, 'StaffDeck Computer Use')
    .replace(/deepseek[\s_-]*harness(?:[\s_-]+runtime(?:[-_]bin)?)?|@deepseek-ai\/dsh[\w-]*|Harness\s+v[23](?:\s+engine)?/gi, 'StaffDeck execution service')
    .replace(/HARNESS_V3_(?:ENGINE_)?ERROR/g, 'EXECUTION_FAILED');
}
