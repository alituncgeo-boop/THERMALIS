import { describe, expect, it } from "vitest";
import { connectionTone, formatBytes, percent } from "./dataModel";

describe("formatBytes", () => {
  it("labels units consistently with their base and never invents unknown values", () => {
    expect(formatBytes(0, "en-GB")).toBe("0 B");
    // Ondalık (SI): bulut envanteri 217.155.849.063 B = 217,2 GB (= 202,2 GiB).
    expect(formatBytes(217_155_849_063, "en-GB")).toBe("217.2 GB");
    expect(formatBytes(217_155_849_063, "en-GB", "iec")).toBe("202.2 GiB");
    expect(formatBytes(1500, "en-GB")).toBe("1.5 kB");
    expect(formatBytes(1536, "en-GB", "iec")).toBe("1.5 KiB");
    expect(formatBytes(20 * 1024 ** 3, "en-GB", "iec")).toBe("20 GiB");
    expect(formatBytes(20 * 1024 ** 3, "en-GB")).toBe("21.5 GB");
    expect(formatBytes(1.25e12, "tr-TR")).toBe("1,3 TB");
    expect(formatBytes(null)).toBeNull();
    expect(formatBytes(undefined)).toBeNull();
    expect(formatBytes(-1)).toBeNull();
  });
});

describe("percent", () => {
  it("clamps and refuses to guess without a known total", () => {
    expect(percent(50, 200)).toBe(25);
    expect(percent(300, 200)).toBe(100);
    expect(percent(5, 0)).toBeNull();
    expect(percent(null, 100)).toBeNull();
    expect(percent(10, undefined)).toBeNull();
  });
});

describe("connectionTone", () => {
  it("maps watcher results to tones", () => {
    expect(connectionTone("ok")).toBe("ok");
    expect(connectionTone("offline")).toBe("warn");
    expect(connectionTone("credentials_missing")).toBe("bad");
    expect(connectionTone("disabled")).toBe("muted");
    expect(connectionTone(null)).toBe("muted");
  });
});
