import type { FindingArtifact } from "./api";

interface ScreenshotPair {
  name: string;
  receipt: string;
  base: FindingArtifact;
  head: FindingArtifact;
}

/** Match before/after captures of the same output from one execution. */
export function screenshotComparisons(artifacts: FindingArtifact[]): ScreenshotPair[] {
  const groups = new Map<
    string,
    {
      name: string;
      receipt: string;
      base?: FindingArtifact;
      head?: FindingArtifact;
      ambiguous?: boolean;
    }
  >();
  for (const artifact of artifacts) {
    if (!artifact.media_type.startsWith("image/")) continue;
    for (const check of artifact.checks ?? []) {
      const commit = check.side === "base" ? artifact.source.base_sha : artifact.source.head_sha;
      if (check.commit !== commit) continue;
      const key = JSON.stringify([
        check.receipt_digest,
        check.name,
        artifact.source.base_sha,
        artifact.source.head_sha,
        artifact.source.patch_sha256,
      ]);
      const group = groups.get(key) ?? { name: check.name, receipt: check.receipt_digest };
      const previous = group[check.side];
      if (previous && previous.digest !== artifact.digest) group.ambiguous = true;
      group[check.side] = artifact;
      groups.set(key, group);
    }
  }
  return Array.from(groups.values()).flatMap(({ name, receipt, base, head, ambiguous }) =>
    base && head && !ambiguous ? [{ name, receipt, base, head }] : [],
  );
}
