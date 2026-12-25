import { createFileRoute } from "@tanstack/react-router";

import { ItemMenu } from "@/features/files/ItemMenu";
import { searchText } from "@/features/search/queries";
import { SearchPage } from "@/features/search/SearchPage";

import { useFileDialogs } from "./-use-file-dialogs";

export const Route = createFileRoute("/search")({
  validateSearch: (search): { q: string } => ({ q: searchText(search) }),
  component: Search,
});

function Search() {
  const { q } = Route.useSearch();
  const navigate = Route.useNavigate();
  const { open, share, dialogs } = useFileDialogs();
  return (
    <>
      <SearchPage
        text={q}
        menu={(item) => <ItemMenu item={item} onShare={share} />}
        onOpen={open}
        // Back must not return to the empty search.
        onClear={() => void navigate({ to: "/", replace: true })}
      />
      {dialogs}
    </>
  );
}
