import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useIdentityReady, useViewerId } from "@/hooks/useViewerId";
import { listProjects } from "@/lib/projectsApi";
import { useNavigate } from "@/lib/routing";
import { WorkspacePullRequests } from "./ProjectWorkspace";

export function ProjectReviewIntake({ queue }: { queue: ReactNode }) {
  const [choice, setChoice] = useState("");
  const viewer = useViewerId();
  const ready = useIdentityReady();
  const navigate = useNavigate();
  const projects = useQuery({
    queryKey: ["review-intake-projects", viewer],
    queryFn: listProjects,
    enabled: ready,
  });
  const connected = projects.data?.filter((p) => p.config?.host_id && p.config?.workspace) ?? [];
  const current = connected.find((p) => p.id === choice) ?? connected[0];
  const config = current?.config;
  return (
    <main className="flex h-full min-h-0 flex-col pt-14 md:pt-12">
      <Tabs defaultValue="new" className="min-h-0 flex-1 gap-0">
        <header className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3">
          <h1 className="text-lg font-semibold">Pull request reviews</h1>
          <TabsList aria-label="Review workspace">
            <TabsTrigger value="new">Start a review</TabsTrigger>
            <TabsTrigger value="queue">Review queue</TabsTrigger>
          </TabsList>
        </header>
        <TabsContent value="new" className="min-h-0 overflow-auto">
          <div className="mx-auto w-full max-w-4xl py-3">
            {projects.isPending && (
              <p className="p-3" role="status">
                Loading projects…
              </p>
            )}
            {projects.isError && (
              <div className="space-y-2 p-3">
                <p role="alert">{projects.error.message}</p>
                <Button variant="outline" onClick={() => void projects.refetch()}>
                  Retry
                </Button>
              </div>
            )}
            {projects.isSuccess && !current && (
              <p className="p-3">
                Connect a host and working directory in a Studio project to review its pull
                requests.
              </p>
            )}
            {ready && current && config?.host_id && config.workspace && (
              <>
                <label className="mx-3 grid gap-1 text-xs">
                  Project
                  <select
                    className="h-9 rounded-md border bg-background px-2 text-sm"
                    value={current.id}
                    onChange={(event) => setChoice(event.target.value)}
                  >
                    {connected.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </select>
                </label>
                <WorkspacePullRequests
                  key={current.id}
                  projectId={current.id}
                  target={{ hostId: config.host_id, workspace: config.workspace }}
                  initialView="review"
                  onReviewStarted={(id) => navigate(`/c/${encodeURIComponent(id)}?view=review`)}
                />
              </>
            )}
          </div>
        </TabsContent>
        <TabsContent value="queue" className="min-h-0 overflow-hidden">
          {queue}
        </TabsContent>
      </Tabs>
    </main>
  );
}
