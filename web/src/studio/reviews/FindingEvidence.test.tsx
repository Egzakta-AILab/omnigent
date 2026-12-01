import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { FindingEvidence } from "./FindingEvidence";
import { listFindingEvidence, readFindingEvidence } from "./api";

vi.mock("./api", () => ({
  listFindingEvidence: vi.fn(),
  readFindingEvidence: vi.fn(),
  attachFindingEvidence: vi.fn(),
}));

it("opens the two pinned captures on demand and reports inaccessible evidence", async () => {
  const sides = ["base", "head"] as const;
  vi.mocked(listFindingEvidence).mockResolvedValue(
    sides.map((side) => ({
      digest: side,
      media_type: "image/png",
      source: { base_sha: "base", head_sha: "head", patch_sha256: "patch" },
      provenance: "uploaded",
      byte_size: 10,
      attached_at: 1,
      checks: [{ name: "journey.png", side, receipt_digest: "receipt", commit: side }],
    })),
  );
  vi.mocked(readFindingEvidence).mockRejectedValue(new Error("Evidence is unavailable"));
  render(
    <QueryClientProvider client={new QueryClient()}>
      <FindingEvidence
        runId="run"
        findingKey="finding"
        patchDigest="patch"
        viewerId="reviewer"
        canAttach={false}
      />
    </QueryClientProvider>,
  );
  const compare = await screen.findByRole("button", { name: /Compare screenshots/ });
  expect(readFindingEvidence).not.toHaveBeenCalled();
  fireEvent.click(compare);
  expect(screen.getAllByRole("figure")).toHaveLength(2);
  await waitFor(() => expect(screen.getAllByRole("alert")).toHaveLength(2));
  for (const side of sides) {
    expect(readFindingEvidence).toHaveBeenCalledWith(
      "run",
      "finding",
      side,
      expect.any(AbortSignal),
    );
  }
  fireEvent.click(compare);
  expect(screen.queryByRole("figure")).toBeNull();
});
