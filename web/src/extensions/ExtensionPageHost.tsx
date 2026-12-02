import { ProjectReviewIntake } from "@/studio/ProjectReviewIntake";
import type { ResolvedExtensionPage } from "./types";
import { useRefreshExtensions } from "./ExtensionProvider";
import { ExtensionViewHost } from "./ExtensionViewHost";
import { useExtensionHostServices } from "./services/useExtensionHostServices";

export function ExtensionPageHost({ resolved }: { resolved: ResolvedExtensionPage }) {
  const refresh = useRefreshExtensions();
  const { methods, events, dialog } = useExtensionHostServices(resolved.extension);
  const reviewQueue =
    resolved.extension.id === "egzakta.review" && resolved.page.id === "egzakta.review.queue";
  const page = (
    <>
      <ExtensionViewHost
        inset={reviewQueue ? false : undefined}
        extension={resolved.extension}
        page={resolved.page}
        refresh={refresh}
        methods={methods}
        events={events}
      />
      {dialog}
    </>
  );
  return reviewQueue ? <ProjectReviewIntake queue={page} /> : page;
}
