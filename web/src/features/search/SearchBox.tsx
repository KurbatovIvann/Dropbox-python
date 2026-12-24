import { useEffect, useRef, useState } from "react";

import { SearchIcon } from "@/components/icons";

import { MAX_LENGTH, MIN_LENGTH } from "./queries";

const DELAY_MS = 250;

interface SearchBoxProps {
  /** The search in the address; empty on every other page. */
  text: string;
  /** The path of the open page, or of the one that is loading. */
  page: string;
  /** Gets the empty text when the search was cleared. */
  onSearch: (text: string) => void;
}

const isMac = /Mac|iP(hone|ad|od)/.test(navigator.userAgent);

/**
 * Searches all folders shortly after the last key, or at once on Enter. Ctrl+K (⌘K on a Mac) gets
 * here from anywhere on the page.
 */
export function SearchBox({ text, page, onSearch }: SearchBoxProps) {
  const input = useRef<HTMLInputElement>(null);
  const [typed, setTyped] = useState(text);
  // What the address says, or will say once our own change arrives there.
  const [known, setKnown] = useState(text);
  const [address, setAddress] = useState({ text, page });

  if (address.text !== text || address.page !== page) {
    setAddress({ text, page });
    // Changed from outside (Back, a link): show it, and drop a search that has not begun. Our own
    // change always brings a new text, the one we know, and must not undo newer typing.
    if (text !== known || text === address.text) {
      setKnown(text);
      setTyped(text);
    }
  }

  const next = typed.trim();
  // One letter is no search yet, unless it is what is left of one.
  const isNew = next !== known && (next.length >= MIN_LENGTH || known !== "");

  function search() {
    if (!isNew) return;
    setKnown(next);
    onSearch(next);
  }

  useEffect(() => {
    if (!isNew) return;
    const timer = setTimeout(() => {
      setKnown(next);
      onSearch(next);
    }, DELAY_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [isNew, next, onSearch]);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      // By the place of the key, so it works in a Cyrillic layout too.
      if (event.code !== "KeyK" || !(isMac ? event.metaKey : event.ctrlKey)) return;
      if (event.altKey || event.shiftKey) return;
      // Behind an open dialog the box cannot get the focus.
      if (document.querySelector("dialog[open]")) return;
      event.preventDefault();
      input.current?.focus();
      input.current?.select();
    }
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
    };
  }, []);

  return (
    <form
      role="search"
      className="group relative md:max-w-130"
      onSubmit={(event) => {
        event.preventDefault();
        search();
      }}
    >
      <label htmlFor="search-files" className="sr-only">
        Search files
      </label>
      <SearchIcon className="pointer-events-none absolute top-3 left-3.5 text-muted-foreground" />
      <input
        ref={input}
        id="search-files"
        type="search"
        placeholder="Search all files and folders"
        aria-keyshortcuts={isMac ? "Meta+K" : "Control+K"}
        data-testid="search-input"
        maxLength={MAX_LENGTH}
        value={typed}
        onChange={(event) => {
          setTyped(event.target.value);
        }}
        className="h-11 w-full rounded-lg bg-secondary pr-3.5 pl-11 text-base outline-none placeholder:text-muted-foreground focus-visible:ring-[3px] focus-visible:ring-ring"
      />
      {typed === "" && (
        <kbd
          aria-hidden="true"
          className="pointer-events-none absolute top-2.5 right-3 rounded-md border bg-background px-1.5 py-0.5 font-sans text-xs text-muted-foreground group-focus-within:hidden max-md:hidden"
        >
          {isMac ? "⌘K" : "Ctrl K"}
        </kbd>
      )}
    </form>
  );
}
