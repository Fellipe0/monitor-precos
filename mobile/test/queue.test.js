import { describe, expect, it } from "vitest";
import { dropDone, enqueue, label, newItem, remove, sendable, settle, withPending } from "../src/queue.js";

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

const action = (fields, at = 100) => newItem({ kind: "action", ...fields }, at);

describe("ações guardadas para o PC", () => {
  const pause = { target: "product", id: 3, do: "pause", title: "Cooktop" };

  it("a mesma ação duas vezes vira uma só", () => {
    const first = enqueue([], action(pause));
    const again = enqueue(first.queue, action(pause));
    expect(again.duplicate).toBe(true);
    expect(again.queue).toHaveLength(1);
  });

  it("a ação mais nova sobre a mesma coisa toma o lugar da anterior", () => {
    const first = enqueue([], action(pause));
    const back = enqueue(first.queue, action({ ...pause, do: "monitor" }));
    expect(back.duplicate).toBe(false);
    expect(back.queue.map((i) => i.do)).toEqual(["monitor"]);
  });

  it("alerta e situação do mesmo produto convivem; produtos diferentes também", () => {
    let q = enqueue([], action(pause)).queue;
    q = enqueue(q, action({ ...pause, do: "threshold", pct: "8" })).queue;
    q = enqueue(q, action({ ...pause, id: 4 })).queue;
    q = enqueue(q, action({ ...pause, target: "flight" })).queue;
    expect(q).toHaveLength(4);
  });

  it("gatilho novo do alerta troca o anterior", () => {
    let q = enqueue([], action({ ...pause, do: "threshold", pct: "8" })).queue;
    q = enqueue(q, action({ ...pause, do: "threshold", pct: "9" })).queue;
    expect(q.map((i) => i.pct)).toEqual(["9"]);
  });

  it("feita pelo PC, fica marcada até a lista nova chegar, e não vai de novo", () => {
    const { queue } = enqueue([], action(pause));
    const { queue: after } = settle(queue, { req: queue[0].req, ok: true });
    expect(after[0].done).toBe(true);
    expect(sendable(after)).toEqual([]);
    expect(dropDone(after)).toEqual([]);
  });

  it("nome da ação na fila diz o que vai ser feito e em quê", () => {
    expect(label(action(pause))).toBe("Pausar: Cooktop");
    expect(label(action({ ...pause, do: "threshold", pct: "7.5" }))).toBe("Alertar com 7,5% abaixo: Cooktop");
    expect(label(action({ target: "store", id: 1, do: "block", title: "Kabum" }))).toBe("Bloquear loja: Kabum");
    expect(label(action({ ...pause, do: "trash" }))).toBe("Mover para a lixeira: Cooktop");
  });
});

describe("a tela com o que está guardado", () => {
  const snapshot = {
    products: [
      { id: 3, title: "Cooktop", image: "https://img/c.jpg", status: "monitoring", reference: "100.00", threshold: "5" },
      { id: 4, title: "Fone", status: "paused" },
    ],
    flights: [{ id: 7, title: "Rio → Salvador", status: "monitoring", reference: "900.00", threshold: "5", alert_price: "855.00" }],
    stores: [{ id: 1, name: "Kabum", enabled: true }],
    trash: { days: 30, products: [{ id: 9, title: "Velho", image: null, trashed_at: 50 }], flights: [] },
  };

  it("sem nada guardado, é a lista do PC", () => {
    expect(withPending(snapshot, [])).toBe(snapshot);
  });

  it("pausar, alerta e bloquear aparecem na hora, marcados como aguardando o PC", () => {
    const q = [
      action({ target: "product", id: 3, do: "pause" }),
      action({ target: "flight", id: 7, do: "threshold", pct: "10" }),
      action({ target: "store", id: 1, do: "block" }),
    ];
    const view = withPending(snapshot, q);
    expect(view.products[0]).toMatchObject({ status: "paused", pending: true });
    expect(view.flights[0]).toMatchObject({ threshold: "10", alert_price: "810.00", pending: true });
    expect(view.stores[0]).toMatchObject({ enabled: false, pending: true });
    expect(snapshot.products[0].status).toBe("monitoring"); // a lista do PC não muda
  });

  it("lixeira tira da lista e põe na lixeira; restaurar tira da lixeira", () => {
    const q = [action({ target: "product", id: 3, do: "trash" }, 200), action({ target: "product", id: 9, do: "restore" })];
    const view = withPending(snapshot, q);
    expect(view.products.map((p) => p.id)).toEqual([4]);
    expect(view.trash.products).toEqual([{ id: 3, title: "Cooktop", image: "https://img/c.jpg", trashed_at: 200, pending: true }]);
  });

  it("ação que o PC já fez continua valendo até a lista nova, sem a marca de aguardando", () => {
    const q = [{ ...action({ target: "store", id: 1, do: "block" }), done: true }];
    const view = withPending(snapshot, q);
    expect(view.stores[0].enabled).toBe(false);
    expect(view.stores[0].pending).toBeFalsy();
  });

  it("ação recusada pelo PC não muda a tela", () => {
    const q = [{ ...action({ target: "product", id: 3, do: "pause" }), error: "Sem vaga" }];
    expect(withPending(snapshot, q).products[0].status).toBe("monitoring");
  });

  it("antes da primeira lista do PC, nada para mostrar", () => {
    expect(withPending(null, [action({ target: "product", id: 3, do: "pause" })])).toBe(null);
  });
});
