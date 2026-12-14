import { describe, expect, it } from "vitest";
import { enqueue, label, newItem, remove, sendable, settle } from "../src/queue.js";

const product = (url, extra = {}) => newItem({ kind: "product", url, title: null, ...extra }, 100);

describe("fila do que foi cadastrado no celular", () => {
  it("cada item ganha um id de pedido próprio e a hora do cadastro", () => {
    const a = product("https://loja.com/a");
    const b = product("https://loja.com/a");
    expect(a.req).toMatch(/^[0-9a-f]{16,}$/);
    expect(a.req).not.toBe(b.req);
    expect(a).toMatchObject({ kind: "product", url: "https://loja.com/a", at: 100 });
  });

  it("o mesmo link guardado duas vezes vira um item só", () => {
    const first = enqueue([], product("https://loja.com/a"));
    const again = enqueue(first.queue, product(" https://loja.com/a "));
    expect(again.duplicate).toBe(true);
    expect(again.queue).toHaveLength(1);
    expect(again.item.req).toBe(first.item.req);
  });

  it("link com erro guardado de novo entra como pedido novo no lugar do antigo", () => {
    const first = enqueue([], product("https://loja.com/a"));
    const failed = settle(first.queue, { req: first.item.req, ok: false, error: "A loja bloqueou" }).queue;
    const again = enqueue(failed, product("https://loja.com/a"));
    expect(again.duplicate).toBe(false);
    expect(again.queue).toHaveLength(1);
    expect(again.queue[0].req).not.toBe(first.item.req);
  });

  it("resposta boa do PC tira o item da fila", () => {
    const { queue, item } = enqueue([], product("https://loja.com/a"));
    const r = settle(queue, { req: item.req, ok: true, title: "Cooktop", already: false });
    expect(r.queue).toEqual([]);
    expect(r.item.req).toBe(item.req);
  });

  it("recusa do PC fica no item com o motivo e não é mandada de novo", () => {
    const { queue, item } = enqueue([], product("https://meli.la/x"));
    const r = settle(queue, { req: item.req, ok: false, needs_title: true, error: "Digite o nome" });
    expect(r.queue[0]).toMatchObject({ error: "Digite o nome", needsTitle: true });
    expect(sendable(r.queue)).toEqual([]);
  });

  it("PC que ainda não sabe fazer o cadastro: o item espera e continua sendo mandado", () => {
    const { queue, item } = enqueue([], newItem({ kind: "flight", origin: "GRU", destination: "LIS" }, 1));
    const r = settle(queue, { req: item.req, ok: false, retry: true, error: "Atualize o PC" });
    expect(r.queue[0]).toMatchObject({ note: "Atualize o PC" });
    expect(r.queue[0].error).toBeUndefined();
    expect(sendable(r.queue)).toHaveLength(1);
  });

  it("resposta de pedido que não está na fila não muda nada", () => {
    const { queue } = enqueue([], product("https://loja.com/a"));
    const r = settle(queue, { req: "outro", ok: true });
    expect(r.queue).toBe(queue);
    expect(r.item).toBeNull();
  });

  it("remover tira só o item escolhido", () => {
    const a = enqueue([], product("https://loja.com/a"));
    const b = enqueue(a.queue, product("https://loja.com/b"));
    expect(remove(b.queue, a.item.req).map((i) => i.url)).toEqual(["https://loja.com/b"]);
  });

  it("nome do item: o digitado, senão a loja do link", () => {
    expect(label(product("https://www.kabum.com.br/produto/1", { title: "Cooktop" }))).toBe("Cooktop");
    expect(label(product("https://www.kabum.com.br/produto/1"))).toBe("kabum.com.br");
    expect(label(product("não é link"))).toBe("não é link");
    expect(label(newItem({ kind: "flight", origin: "GRU", destination: "LIS" }, 1))).toBe("Voo GRU → LIS");
  });
});

describe("voo na fila", () => {
  const flight = (extra = {}) =>
    newItem({ kind: "flight", origin: "GRU", destination: "Lisboa", outbound: "2027-03-12", return_date: null, adults: 1, children: 0, infants: 0, nonstop: false, ...extra }, 1);

  it("o mesmo voo guardado duas vezes vira um item só", () => {
    const first = enqueue([], flight());
    const again = enqueue(first.queue, flight({ destination: " lisboa " }));
    expect(again.duplicate).toBe(true);
    expect(again.queue).toHaveLength(1);
  });

  it("outra data ou outras pessoas é outro voo", () => {
    const first = enqueue([], flight());
    expect(enqueue(first.queue, flight({ outbound: "2027-03-13" })).duplicate).toBe(false);
    expect(enqueue(first.queue, flight({ adults: 2 })).duplicate).toBe(false);
  });

  it("produto e voo nunca são o mesmo cadastro", () => {
    const first = enqueue([], flight());
    expect(enqueue(first.queue, product("https://loja.com/a")).duplicate).toBe(false);
  });
});
