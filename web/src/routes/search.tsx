import { createFileRoute } from "@tanstack/react-router";

import { ItemMenu } from "@/features/files/ItemMenu";
import { searchText } from "@/features/search/queries";
import { SearchPage } from "@/features/search/SearchPage";
import { useShare } from "@/features/sharing/use-share";

export const Route = createFileRoute("/search")({
  validateSearch: (search): { q: string } => ({ q: searchText(search) }),
  component: Search,
});

function Search() {
  const { q } = Route.useSearch();
  const navigate = Route.useNavigate();
  const { share, shareDialog } = useShare();
  return (
    <>
      <SearchPage
        text={q}
        menu={(item) => <ItemMenu item={item} onShare={share} />}
        onClear={() => void navigate({ to: "/" })}
      />
      {shareDialog}
    </>
  );
}
