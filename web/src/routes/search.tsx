import { createFileRoute } from "@tanstack/react-router";

import { ItemMenu } from "@/features/files/ItemMenu";
import { searchText } from "@/features/search/queries";
import { SearchPage } from "@/features/search/SearchPage";

export const Route = createFileRoute("/search")({
  validateSearch: (search): { q: string } => ({ q: searchText(search) }),
  component: Search,
});

function Search() {
  const { q } = Route.useSearch();
  const navigate = Route.useNavigate();
  return (
    <SearchPage
      text={q}
      menu={(item) => <ItemMenu item={item} />}
      onClear={() => void navigate({ to: "/" })}
    />
  );
}
