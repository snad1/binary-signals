import { describe, expect, it } from "vitest";

import { localInputToUtc, offsetLabel, presetRange, rangeQuery, startOfDayMs, zoneOffsetMs } from "./range";

const iso = (s: string) => Date.parse(s);
const sec = (s: string) => Date.parse(s) / 1000;

describe("offsetLabel", () => {
  it("shows the zone's UTC offset, half hours and DST included", () => {
    expect(offsetLabel("UTC", iso("2026-12-02T10:00:00Z"))).toBe("UTC+00:00");
    expect(offsetLabel("Africa/Accra", iso("2026-12-02T10:00:00Z"))).toBe("UTC+00:00");
    expect(offsetLabel("Asia/Kolkata", iso("2026-12-02T10:00:00Z"))).toBe("UTC+05:30");
    expect(offsetLabel("America/New_York", iso("2026-12-02T10:00:00Z"))).toBe("UTC-05:00");
    expect(offsetLabel("America/New_York", iso("2026-07-02T10:00:00Z"))).toBe("UTC-04:00");
  });
});

describe("zoneOffsetMs", () => {
  it("knows winter and summer offsets", () => {
    expect(zoneOffsetMs("UTC", iso("2026-12-02T10:00:00Z"))).toBe(0);
    expect(zoneOffsetMs("Europe/Berlin", iso("2026-12-02T10:00:00Z"))).toBe(3600_000);
    expect(zoneOffsetMs("Europe/Berlin", iso("2026-07-02T10:00:00Z"))).toBe(7200_000);
    expect(zoneOffsetMs("America/New_York", iso("2026-12-02T10:00:00Z"))).toBe(-5 * 3600_000);
  });
});

describe("presetRange", () => {
  const now = iso("2026-12-02T10:15:00Z");

  it("today and yesterday in UTC", () => {
    expect(presetRange("today", now, "UTC")).toEqual({ from: sec("2026-12-02T00:00:00Z") });
    expect(presetRange("yesterday", now, "UTC")).toEqual({
      from: sec("2026-12-01T00:00:00Z"),
      to: sec("2026-12-02T00:00:00Z"),
    });
  });

  it("today starts at local midnight in Berlin (23:00 UTC the day before)", () => {
    expect(presetRange("today", now, "Europe/Berlin")).toEqual({ from: sec("2026-12-01T23:00:00Z") });
  });

  it("uses the local date, not the UTC date, near midnight", () => {
    const lateUtc = iso("2026-12-02T23:30:00Z"); // already 3 Dec 00:30 in Berlin
    expect(presetRange("today", lateUtc, "Europe/Berlin")).toEqual({ from: sec("2026-12-02T23:00:00Z") });
    const earlyUtc = iso("2026-12-03T02:00:00Z"); // still 2 Dec 21:00 in New York
    expect(presetRange("today", earlyUtc, "America/New_York")).toEqual({ from: sec("2026-12-02T05:00:00Z") });
  });

  it("7 and 30 days include today", () => {
    expect(presetRange("7d", now, "UTC")).toEqual({ from: sec("2026-11-26T00:00:00Z") });
    expect(presetRange("30d", now, "UTC")).toEqual({ from: sec("2026-11-03T00:00:00Z") });
  });

  it("yesterday across a DST change is 23 hours long", () => {
    const afterSpringForward = iso("2026-03-30T12:00:00Z");
    const r = presetRange("yesterday", afterSpringForward, "Europe/Berlin");
    expect(r).toEqual({ from: sec("2026-03-28T23:00:00Z"), to: sec("2026-03-29T22:00:00Z") });
    expect((r.to ?? 0) - (r.from ?? 0)).toBe(23 * 3600);
  });

  it("all time has no bounds", () => {
    expect(presetRange("all", now, "UTC")).toEqual({});
    expect(rangeQuery({})).toBe("");
  });

  it("custom reads datetime-local values in the chosen zone", () => {
    expect(presetRange("custom", now, "Europe/Berlin", { from: "2026-12-01T07:00", to: "2026-12-02T07:00" })).toEqual({
      from: sec("2026-12-01T06:00:00Z"),
      to: sec("2026-12-02T06:00:00Z"),
    });
    expect(presetRange("custom", now, "UTC", { from: "", to: "2026-12-02T07:00" })).toEqual({
      from: undefined,
      to: sec("2026-12-02T07:00:00Z"),
    });
  });
});

describe("helpers", () => {
  it("startOfDayMs goes back whole calendar days across month ends", () => {
    expect(startOfDayMs(iso("2026-03-01T12:00:00Z"), "UTC", 1)).toBe(iso("2026-02-28T00:00:00Z"));
  });

  it("localInputToUtc rejects junk", () => {
    expect(localInputToUtc("not a date", "UTC")).toBeUndefined();
  });

  it("rangeQuery builds from/to", () => {
    expect(rangeQuery({ from: 1800000000, to: 1800086400 })).toBe("?from=1800000000&to=1800086400");
    expect(rangeQuery({ from: 1800000000 })).toBe("?from=1800000000");
  });
});
