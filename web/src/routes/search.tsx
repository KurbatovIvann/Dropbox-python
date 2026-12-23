import { createFileRoute } from "@tanstack/react-router";

import { searchText } from "@/features/search/queries";
import { SearchPage } from "@/features/search/SearchPage";

export const Route = createFileRoute("/search")({
  validateSearch: (search): { q: string } => ({ q: searchText(search) }),
  component: Search,
});

function Search() {
  const { q } = Route.useSearch();
  const navigate = Route.useNavigate();
  return <SearchPage text={q} onClear={() => void navigate({ to: "/" })} />;
}
