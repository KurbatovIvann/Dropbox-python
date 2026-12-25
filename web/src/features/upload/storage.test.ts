import { http, HttpResponse } from "msw/http";
import { beforeEach, describe, expect, it } from "vitest";

import { fakeServer } from "@/test/api";
import { startSignedIn } from "@/test/app";
import { stubXhr } from "@/test/xhr";

import { putToStorage, StorageUploadError } from "./storage";

const server = fakeServer();
startSignedIn();

describe("putToStorage", () => {
  const URL_ = "https://storage.example.com/bucket/users/u1/f1?X-Amz-Signature=abc";
  // Like the bucket CORS rule (DRO-30): any origin may PUT with a Content-Type header.
  const CORS = { "Access-Control-Allow-Origin": "*" };
  beforeEach(() => {
    server.use(
      http.options(
        "https://storage.example.com/bucket/*",
        () =>
          new HttpResponse(null, {
            status: 204,
            headers: {
              ...CORS,
              "Access-Control-Allow-Methods": "PUT",
              "Access-Control-Allow-Headers": "content-type",
            },
          }),
      ),
    );
  });

  it("PUTs the bytes with the signed headers, without a bearer token or a manual Content-Length", async () => {
    const seen: { auth: string | null; type: string | null; body: string }[] = [];
    server.use(
      http.put("https://storage.example.com/bucket/*", async ({ request }) => {
        seen.push({
          auth: request.headers.get("Authorization"),
          type: request.headers.get("Content-Type"),
          body: await request.text(),
        });
        return new HttpResponse(null, { status: 200, headers: CORS });
      }),
    );
    const progress: number[] = [];

    await putToStorage(URL_, new Blob(["hello"]), {
      headers: { "Content-Type": "text/plain", "Content-Length": "999" },
      onProgress: (fraction) => progress.push(fraction),
    });

    expect(seen).toEqual([{ auth: null, type: "text/plain", body: "hello" }]);
    expect(progress.at(-1)).toBe(1);
  });

  it("reports the fraction sent while the bytes go out", async () => {
    const requests = stubXhr();
    const progress: number[] = [];
    const sent = putToStorage(URL_, new Blob(["hello"]), {
      headers: {},
      onProgress: (fraction) => progress.push(fraction),
    });
    const [xhr] = requests;

    xhr?.progress(50, 200);
    expect(progress).toEqual([0.25]);
    xhr?.progress(100); // The size is not known: no fraction to report.
    xhr?.progress(150, 200);
    expect(progress).toEqual([0.25, 0.75]);

    xhr?.answer(200);
    await sent;
    expect(progress).toEqual([0.25, 0.75, 1]);
  });

  it("rejects with the storage status when storage refuses the PUT", async () => {
    server.use(
      http.put(
        "https://storage.example.com/bucket/*",
        () => new HttpResponse(null, { status: 403, headers: CORS }),
      ),
    );

    const error = await putToStorage(URL_, new Blob(["x"]), { headers: {} }).catch(
      (e: unknown) => e,
    );

    expect(error).toBeInstanceOf(StorageUploadError);
    expect(error).toMatchObject({ status: 403 });
  });

  it("rejects with status 0 on a network failure", async () => {
    server.use(http.put("https://storage.example.com/bucket/*", () => HttpResponse.error()));

    await expect(putToStorage(URL_, new Blob(["x"]), { headers: {} })).rejects.toMatchObject({
      status: 0,
    });
  });
});
