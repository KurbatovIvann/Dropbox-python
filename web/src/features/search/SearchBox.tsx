import { useEffect, useState } from "react";

import { SearchIcon } from "@/components/icons";

import { MAX_LENGTH, MIN_LENGTH } from "./queries";

const DELAY_MS = 250;

interface SearchBoxProps {
  /** The search in the address; empty on every other page. */
  text: string;
  /** The path of the open page, or of the one that is loading. */
  page: string;
  onSearch: (text: string) => void;
}

/** Searches shortly after the last key, or at once on Enter. */
export function SearchBox({ text, page, onSearch }: SearchBoxProps) {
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

  return (
    <form
      role="search"
      className="relative md:max-w-130"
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
        id="search-files"
        type="search"
        placeholder="Search files"
        data-testid="search-input"
        maxLength={MAX_LENGTH}
        value={typed}
        onChange={(event) => {
          setTyped(event.target.value);
        }}
        className="h-11 w-full rounded-lg bg-secondary pr-3.5 pl-11 text-base outline-none placeholder:text-muted-foreground focus-visible:ring-[3px] focus-visible:ring-ring"
      />
    </form>
  );
}
