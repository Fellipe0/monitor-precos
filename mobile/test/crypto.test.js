import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import * as crypto from "../src/crypto.js";

const vectors = JSON.parse(
  readFileSync(new URL("../../tests/fixtures/mobile/vectors.json", import.meta.url), "utf-8"),
);
const secret = crypto.unb64url(vectors.secret);

describe("mesmos vetores que o PC confere (tests/test_mobile_crypto.py)", () => {
  it("abre o conteúdo cifrado pelo PC", async () => {
    expect(await crypto.decrypt(secret, vectors.event.content)).toEqual(vectors.payload);
  });

  it("aceita a assinatura do PC e recusa adulteração", () => {
    expect(crypto.verifyEvent(vectors.event)).toBe(true);
    expect(crypto.verifyEvent({ ...vectors.event, content: "x" })).toBe(false);
    expect(crypto.verifyEvent({ ...vectors.event, sig: "zz" })).toBe(false);
  });

  it("calcula as mesmas etiquetas de caixa postal", async () => {
    for (const [purpose, tag] of Object.entries(vectors.tags)) {
      expect(await crypto.channelTag(secret, purpose)).toBe(tag);
    }
  });

  it("deriva a mesma chave pública", () => {
    expect(crypto.publicKey(vectors.private_key)).toBe(vectors.event.pubkey);
  });
});

describe("conversa com o PC", () => {
  it("cifra o que só a mesma chave abre", async () => {
    const content = await crypto.encrypt(secret, { olá: "preço" });
    expect(await crypto.decrypt(secret, content)).toEqual({ olá: "preço" });
    await expect(crypto.decrypt(new Uint8Array(32), content)).rejects.toThrow();
  });

  it("assina eventos que o PC aceita", () => {
    const key = crypto.newPrivateKey();
    const ev = crypto.signEvent(key, 30078, [["d", "x"]], "conteúdo");
    expect(ev.pubkey).toBe(crypto.publicKey(key));
    expect(crypto.verifyEvent(ev)).toBe(true);
  });

  it("base64url vai e volta", () => {
    const bytes = new Uint8Array([0, 255, 62, 63, 1]);
    expect(crypto.unb64url(crypto.b64url(bytes))).toEqual(bytes);
  });
});
