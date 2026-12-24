import type { ReactNode } from "react";

import { LogoMark } from "@/components/icons";
import { useTheme } from "@/lib/theme";

import { Poster } from "./Poster";

interface AuthScreenProps {
  title: string;
  description: string;
  children: ReactNode;
  footer: ReactNode;
}

/** A form beside the poster on a wide screen, below it on a phone. */
export function AuthScreen({ title, description, children, footer }: AuthScreenProps) {
  // There is no theme switch here, but the page still follows the device.
  useTheme();
  return (
    <div className="flex min-h-dvh flex-col lg:flex-row">
      {/* The poster keeps its colours in the dark theme. */}
      <div className="flex h-[34dvh] max-h-80 min-h-48 flex-col overflow-hidden bg-primary text-primary-foreground lg:sticky lg:top-0 lg:h-dvh lg:max-h-none lg:flex-[1.3]">
        <div className="flex flex-col gap-6 px-6 pt-6 lg:px-12 lg:pt-10">
          <p className="flex items-center gap-2.5 font-display text-2xl font-bold tracking-tight">
            <LogoMark className="[&_.fill-primary]:fill-primary-foreground" />
            Komora
          </p>
          <p className="hidden max-w-xl font-display text-[2.875rem] leading-[1.06] font-[650] tracking-tight text-balance lg:block">
            Private storage for your photos, papers and recordings
          </p>
        </div>
        <Poster className="mt-2 min-h-0 w-full flex-1 lg:mt-6" />
      </div>
      <main className="flex flex-1 justify-center px-6 py-7 lg:items-center lg:px-8 lg:py-12">
        <div className="w-full max-w-92">
          <h1 className="font-display text-3xl font-[650] tracking-tight lg:text-[2.125rem]">
            {title}
          </h1>
          <p className="mt-1.5 text-muted-foreground">{description}</p>
          <div className="mt-6">{children}</div>
          <p className="mt-3 text-muted-foreground">{footer}</p>
        </div>
      </main>
    </div>
  );
}
