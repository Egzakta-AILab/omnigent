import { expect, it } from "vitest";
import type { FindingArtifact } from "./api";
import { screenshotComparisons } from "./screenshotComparisons";

function capture(side: "base" | "head", receipt = "r", name = "result.png"): FindingArtifact {
  return {
    digest: side,
    media_type: "image/png",
    source: { base_sha: "base", head_sha: "head", patch_sha256: "patch" },
    provenance: "uploaded",
    byte_size: 32,
    attached_at: 1,
    checks: [{ name, side, receipt_digest: receipt, commit: side }],
  };
}
it("pairs only matching captures, including identical screenshots on both sides", () => {
  const base = capture("base"),
    head = capture("head");
  expect(screenshotComparisons([head, base])).toEqual([
    { name: "result.png", receipt: "r", base, head },
  ]);
  const same = { ...base, checks: [...base.checks!, ...head.checks!] };
  expect(screenshotComparisons([same])[0]).toMatchObject({ base: same, head: same });
});
it("never pairs missing, ambiguous, unrelated, or wrongly pinned evidence", () => {
  const base = capture("base"),
    head = capture("head");
  for (const other of [
    capture("head", "other"),
    capture("head", "r", "other.png"),
    { ...head, checks: [] },
    { ...head, media_type: "video/mp4" as const },
    { ...head, source: { ...head.source, head_sha: "moved" } },
  ]) {
    expect(screenshotComparisons([base, other])).toEqual([]);
  }
  expect(screenshotComparisons([base, head, { ...head, digest: "different" }])).toEqual([]);
});
