import { createFileRoute } from "@tanstack/react-router";

import { SearchPage } from "@/features/search/SearchPage";

export const Route = createFileRoute("/search")({
  // The router reads a typed-in ?q=2026 as a number.
  validateSearch: ({ q }): { q: string } => ({
    q: typeof q === "string" || typeof q === "number" ? String(q).trim() : "",
  }),
  component: Search,
});

function Search() {
  const { q } = Route.useSearch();
  const navigate = Route.useNavigate();
  return <SearchPage text={q} onClear={() => void navigate({ to: "/" })} />;
}
