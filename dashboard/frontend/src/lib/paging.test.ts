import { describe, expect, it } from "vitest";

import { nextBefore, pagedUrl, pageLabel } from "./paging";

describe("paging", () => {
  it("first page is the plain URL, later pages add before", () => {
    expect(pagedUrl("/api/alerts", null)).toBe("/api/alerts");
    expect(pagedUrl("/api/alerts", 42)).toBe("/api/alerts?before=42");
    expect(pagedUrl("/api/x?limit=5", 7)).toBe("/api/x?limit=5&before=7");
  });

  it("a full page has a next key, a short or empty one is the last", () => {
    const ids = (n: number) => Array.from({ length: n }, (_, i) => ({ id: 100 - i }));
    expect(nextBefore(ids(3), 3, (x) => x.id)).toBe(98);
    expect(nextBefore(ids(2), 3, (x) => x.id)).toBeNull();
    expect(nextBefore([], 3, (x: { id: number }) => x.id)).toBeNull();
  });

  it("labels the rows shown", () => {
    expect(pageLabel(0, 31, 40)).toBe("Rows 1-31 of 40");
    expect(pageLabel(31, 9, 40)).toBe("Rows 32-40 of 40");
    expect(pageLabel(0, 0, 0)).toBe("No rows");
  });
});
