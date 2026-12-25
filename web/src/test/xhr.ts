import { afterEach, vi } from "vitest";

/** A request whose progress and end a test decides. jsdom and MSW report no steps in between. */
class FakeXhr {
  status = 0;
  readonly upload: { onprogress: ((event: ProgressEvent) => void) | null } = { onprogress: null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  readonly open = vi.fn();
  readonly setRequestHeader = vi.fn();
  readonly send = vi.fn();
  readonly abort = () => this.onabort?.();

  /** The browser has sent `loaded` of `total` bytes; without a total it does not know the size. */
  progress(loaded: number, total?: number) {
    const event = new ProgressEvent("progress", {
      lengthComputable: total !== undefined,
      loaded,
      total: total ?? 0,
    });
    this.upload.onprogress?.(event);
  }

  /** The server has answered. */
  answer(status: number) {
    this.status = status;
    this.onload?.();
  }
}

/** Replace XMLHttpRequest until the test ends. The list fills with the requests made. */
export function stubXhr(): FakeXhr[] {
  const requests: FakeXhr[] = [];
  vi.stubGlobal(
    "XMLHttpRequest",
    class extends FakeXhr {
      constructor() {
        super();
        requests.push(this);
      }
    },
  );
  return requests;
}

afterEach(() => {
  vi.unstubAllGlobals();
});
