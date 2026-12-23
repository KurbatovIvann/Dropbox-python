import { useEffect, useState } from "react";

import { CheckIcon, LinkIcon } from "@/components/icons";
import { useNotify } from "@/components/Notice";
import { Button } from "@/components/ui/button";

import { linkAddress, type SharedLink } from "./queries";

const SAYS_COPIED_FOR_MS = 2_500;

interface CopyButtonProps {
  link: SharedLink;
  variant?: "default" | "outline";
  /** The link was copied already when it was created. */
  copiedAtFirst?: boolean;
  /** For a list of links: tells the buttons apart. */
  label?: string;
}

export function CopyButton({ link, variant, copiedAtFirst = false, label }: CopyButtonProps) {
  const notify = useNotify();
  const [copied, setCopied] = useState(copiedAtFirst);

  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => {
      setCopied(false);
    }, SAYS_COPIED_FOR_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [copied]);

  async function copy() {
    if (await copyAddress(link)) setCopied(true);
    else notify({ text: `Could not copy. The link is ${linkAddress(link)}`, isError: true });
  }

  return (
    <Button
      variant={variant}
      aria-label={copied ? undefined : label}
      data-testid="link-copy"
      className="w-28"
      onClick={() => void copy()}
    >
      {copied ? <CheckIcon /> : <LinkIcon />}
      <span aria-live="polite">{copied ? "Copied" : "Copy"}</span>
    </Button>
  );
}

/** False where the browser does not allow it, e.g. too long after the click. */
export async function copyAddress(link: SharedLink): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(linkAddress(link));
    return true;
  } catch {
    return false;
  }
}
