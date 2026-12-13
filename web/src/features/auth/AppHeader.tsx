import { Button } from "@/components/ui/button";

interface AppHeaderProps {
  email: string;
  onSignOut: () => void;
}

export function AppHeader({ email, onSignOut }: AppHeaderProps) {
  return (
    <header className="border-b">
      <div className="mx-auto flex max-w-4xl items-center justify-between gap-4 px-6 py-3">
        <span className="font-semibold">Dropbox-python</span>
        <div className="flex items-center gap-3">
          <span className="text-sm text-muted-foreground" data-testid="header-email">
            {email}
          </span>
          <Button variant="outline" size="sm" onClick={onSignOut} data-testid="sign-out-button">
            Sign out
          </Button>
        </div>
      </div>
    </header>
  );
}
