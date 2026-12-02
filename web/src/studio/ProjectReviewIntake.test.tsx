import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import type * as Identity from "@/lib/identity";
import { ProjectReviewIntake } from "./ProjectReviewIntake";

vi.mock("@/hooks/useViewerId", () => ({
  useViewerId: () => "viewer",
  useIdentityReady: () => true,
}));
vi.mock("@/lib/projectsApi", () => ({
  listProjects: async () => [
    { id: "missing", name: "Unconnected", config: {} },
    { id: "p", name: "Product", config: { host_id: "worker", workspace: "/work" } },
  ],
}));
vi.mock("./RepositorySettingsDialog", () => ({
  requestSettings: async () => ({
    repositories: [{ path: ".", checkout: "ready", role: "active" }],
  }),
}));
vi.mock("@/lib/identity", async (original) => ({
  ...(await original<typeof Identity>()),
  authenticatedFetch: async (url: string) => {
    const request = new URL(url, "https://example.com");
    expect(request.pathname).toBe("/v1/projects/p/studio/pull-requests");
    expect(request.searchParams.get("host_id")).toBe("worker");
    expect(request.searchParams.get("repository")).toBe(".");
    return Response.json({
      pull_requests: [
        {
          number: 7,
          title: "Fix task routing",
          url: "https://github.com/example/product/pull/7",
          base_ref: "main",
          head_ref: "patch",
        },
      ],
    });
  },
}));

it("opens the connected project's pull requests and keeps the existing queue reachable", async () => {
  const user = userEvent.setup();
  render(
    <MemoryRouter>
      <QueryClientProvider client={new QueryClient()}>
        <ProjectReviewIntake queue={<div>Existing reviews</div>} />
      </QueryClientProvider>
    </MemoryRouter>,
  );
  expect(await screen.findByRole("button", { name: /Fix task routing/ })).toBeVisible();
  const search = screen.getByRole("searchbox");
  await user.type(search, "missing");
  expect(screen.queryByRole("button", { name: /Fix task routing/ })).toBeNull();
  await user.clear(search);
  await user.type(search, "#7");
  expect(screen.getByRole("button", { name: /Fix task routing/ })).toBeVisible();
  expect(screen.queryByRole("option", { name: "Unconnected" })).toBeNull();
  await user.click(screen.getByRole("tab", { name: "Review queue" }));
  expect(screen.getByText("Existing reviews")).toBeVisible();
});
