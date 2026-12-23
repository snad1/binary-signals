/** Keyset paging of the dashboard's long lists (audit log, alerts, histories, invites): the first page is the plain
 *  URL (the server's default page size), the next ones add `before=<last key seen>`. A page shorter than the size
 *  is the last one. */
export function pagedUrl(path: string, before: number | null): string {
  if (before === null) return path;
  return `${path}${path.includes("?") ? "&" : "?"}before=${before}`;
}

export function nextBefore<T>(page: T[], size: number, key: (x: T) => number): number | null {
  return page.length >= size ? key(page[page.length - 1]) : null;
}

/** "Rows 51-100 of 230" for an offset page. */
export function pageLabel(offset: number, shown: number, total: number): string {
  if (!total) return "No rows";
  return `Rows ${offset + 1}-${offset + shown} of ${total}`;
}
