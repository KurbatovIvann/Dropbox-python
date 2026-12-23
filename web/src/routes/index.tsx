import { createFileRoute } from "@tanstack/react-router";

import { FilesPage } from "@/features/files/FilesPage";

export const Route = createFileRoute("/")({
  component: () => <FilesPage />,
});
