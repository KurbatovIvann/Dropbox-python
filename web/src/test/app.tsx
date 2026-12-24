import { render } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach } from "vitest";

import { App } from "@/app/App";
import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { ANN } from "./api";

/** Every test of the file starts with this person signed in. */
export function startSignedIn(email = ANN) {
  beforeEach(async () => {
    const auth = createMockAuthAdapter(sessionStorage);
    setAuthAdapter(auth);
    await auth.signIn(email, "password-1");
  });
}

/** Opens the whole app at an address, as a browser does. */
export function openApp(path = "/") {
  window.history.pushState({}, "", path);
  render(<App />);
  return userEvent.setup();
}
