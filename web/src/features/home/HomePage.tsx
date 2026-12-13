import { useState } from "react";

import { Button } from "@/components/ui/button";

// Placeholder home page. Real screens arrive in phase 1.
export function HomePage() {
  const [clicks, setClicks] = useState(0);

  return (
    <main className="mx-auto flex max-w-2xl flex-col items-start gap-6 px-6 py-16">
      <h1 className="text-3xl font-semibold tracking-tight">Dropbox-python</h1>
      <p className="text-muted-foreground">
        File storage built by AI agents. The frontend skeleton is up; real screens come next.
      </p>
      <Button
        data-testid="home-hello-button"
        onClick={() => {
          setClicks((n) => n + 1);
        }}
      >
        {clicks === 0 ? "Say hello" : `Hello × ${String(clicks)}`}
      </Button>
    </main>
  );
}
