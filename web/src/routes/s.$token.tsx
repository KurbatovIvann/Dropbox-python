import { createFileRoute } from "@tanstack/react-router";

import { PublicFilePage } from "@/features/sharing/PublicFilePage";

export const Route = createFileRoute("/s/$token")({
  component: Shared,
});

function Shared() {
  const { token } = Route.useParams();
  return <PublicFilePage key={token} token={token} />;
}
