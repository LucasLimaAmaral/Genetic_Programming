# -*- coding: utf-8 -*-
"""Consultas usadas nos testes do TCC, todas sobre o banco de e-commerce gerado por
populate_ecommerce_db.py.

Cada consulta é descrita por partes (tabelas, condições de junção, filtros) e é escrita de
duas formas equivalentes, como um desenvolvedor poderia escrevê-la:

  forma "join"     – FROM t1 JOIN t2 ON ... JOIN t3 ON ...   WHERE <filtros>
  forma "virgulas" – FROM t1, t2, t3                         WHERE <junções> AND <filtros>

O conversor SQL → álgebra traduz a forma "join" em junções θ e a forma "virgulas" em
produtos cartesianos seguidos de uma seleção. As duas são equivalentes, mas a expressão
algébrica inicial é muito diferente. Comparar as duas mostra quanto a qualidade da
expressão gerada depende da escrita do SQL, e se a programação genética chega ao mesmo
ponto partindo de qualquer uma delas.

Pode acrescentar consultas: basta seguir o mesmo formato. Os filtros devem citar só um
alias cada (ex.: "o.status = 'paid'"), para a etapa de estimativas conseguir contá-los
tabela por tabela.
"""

CONSULTAS = [
    {"id": "Q1", "descricao": "Pedidos cancelados de clientes com endereço de entrega em Roraima",
     "select": "u.full_name, o.order_id, o.total_amount",
     "tabelas": [("users", "u"), ("orders", "o"), ("addresses", "a")],
     "juncoes": ["u.user_id = o.user_id", "o.address_id = a.address_id"],
     "filtros": ["a.state = 'RR'", "o.status = 'cancelled'"]},
    {"id": "Q2", "descricao": "Pagamentos recusados via PayPal de usuários banidos com muitos pontos de fidelidade",
     "select": "u.email, p.amount",
     "tabelas": [("payments", "p"), ("orders", "o"), ("users", "u"), ("user_profiles", "up")],
     "juncoes": ["p.order_id = o.order_id", "o.user_id = u.user_id", "up.user_id = u.user_id"],
     "filtros": ["u.status = 'banned'", "p.method = 'paypal'", "p.status = 'declined'", "up.loyalty_points > 4000"]},
    {"id": "Q3", "descricao": "Itens de cor dourada de produtos de ciclismo em pedidos entregues",
     "select": "pr.name, oi.quantity, oi.unit_price",
     "tabelas": [("order_items", "oi"), ("product_variants", "v"), ("products", "pr"), ("categories", "c"),
                 ("orders", "o")],
     "juncoes": ["oi.variant_id = v.variant_id", "v.product_id = pr.product_id", "pr.category_id = c.category_id",
                 "oi.order_id = o.order_id"],
     "filtros": ["c.name = 'Ciclismo'", "o.status = 'delivered'", "v.color = 'Dourado'"]},
    {"id": "Q4", "descricao": "Quantidade e valor de pedidos pagos com Pix por usuários ativos, por UF, desde 2026",
     "select": "a.state, COUNT(*) AS pedidos, SUM(o.total_amount) AS total",
     "tabelas": [("orders", "o"), ("payments", "p"), ("addresses", "a"), ("users", "u")],
     "juncoes": ["p.order_id = o.order_id", "a.address_id = o.address_id", "u.user_id = o.user_id"],
     "filtros": ["p.method = 'pix'", "u.status = 'active'", "o.created_at >= '2026-01-01'"],
     "group_by": "a.state"},
    {"id": "Q5", "descricao": "Variações com estoque baixo de produtos fornecidos da Alemanha com prazo acima de 30 dias",
     "select": "s.company_name, pr.sku, v.variant_sku",
     "tabelas": [("suppliers", "s"), ("product_suppliers", "ps"), ("products", "pr"), ("product_variants", "v"),
                 ("categories", "c")],
     "juncoes": ["s.supplier_id = ps.supplier_id", "ps.product_id = pr.product_id", "v.product_id = pr.product_id",
                 "pr.category_id = c.category_id"],
     "filtros": ["s.country = 'Alemanha'", "ps.lead_time_days > 30", "v.stock_qty < 10", "c.depth = 1"]},
    {"id": "Q6", "descricao": "Avaliações com nota 1 de produtos acima de R$ 4.000 feitas por clientes do Acre",
     "select": "u.full_name, pr.name, r.rating",
     "tabelas": [("reviews", "r"), ("users", "u"), ("products", "pr"), ("addresses", "a")],
     "juncoes": ["r.user_id = u.user_id", "r.product_id = pr.product_id", "a.user_id = u.user_id"],
     "filtros": ["a.is_default = TRUE", "a.state = 'AC'", "r.rating = 1", "pr.base_price > 4000"]},
    {"id": "Q7", "descricao": "Pedidos devolvidos, pagos com boleto, que usaram cupom de mais de 50%",
     "select": "u.email, o.order_id, cp.code, sh.carrier",
     "tabelas": [("shipments", "sh"), ("orders", "o"), ("order_coupons", "oc"), ("coupons", "cp"), ("users", "u"),
                 ("payments", "p")],
     "juncoes": ["sh.order_id = o.order_id", "oc.order_id = o.order_id", "oc.coupon_id = cp.coupon_id",
                 "o.user_id = u.user_id", "p.order_id = o.order_id"],
     "filtros": ["sh.status = 'returned'", "cp.discount_pct > 50", "p.method = 'boleto'"]},
    {"id": "Q8", "descricao": "Produtos inativos de perfumaria nas listas de desejos de usuários com cadastro pendente",
     "select": "u.full_name, pr.name",
     "tabelas": [("wishlist_items", "wi"), ("wishlists", "w"), ("users", "u"), ("products", "pr"), ("categories", "c")],
     "juncoes": ["wi.wishlist_id = w.wishlist_id", "w.user_id = u.user_id", "wi.product_id = pr.product_id",
                 "pr.category_id = c.category_id"],
     "filtros": ["c.name = 'Perfumaria'", "pr.is_active = FALSE", "u.status = 'pending'"]},
]

# ── Consultas de tamanho crescente (escalabilidade) ────────────────────────────────────────
# As tabelas entram sempre nesta ordem; cada uma se liga a uma anterior por chave
# estrangeira e traz um filtro próprio. A consulta com k tabelas usa as k primeiras.
CADEIA = [
    ("users", "u", None, "u.status = 'banned'"),
    ("orders", "o", "o.user_id = u.user_id", "o.status = 'refunded'"),
    ("order_items", "oi", "oi.order_id = o.order_id", "oi.quantity = 4"),
    ("product_variants", "v", "oi.variant_id = v.variant_id", "v.color = 'Dourado'"),
    ("products", "pr", "v.product_id = pr.product_id", "pr.is_active = TRUE"),
    ("categories", "c", "pr.category_id = c.category_id", "c.depth = 1"),
    ("payments", "p", "p.order_id = o.order_id", "p.method = 'credit_card'"),
    ("shipments", "sh", "sh.order_id = o.order_id", "sh.status = 'returned'"),
    ("addresses", "a", "o.address_id = a.address_id", "a.state = 'SP'"),
    ("user_profiles", "up", "up.user_id = u.user_id", "up.loyalty_points > 1000"),
    ("product_suppliers", "ps", "ps.product_id = pr.product_id", "ps.lead_time_days > 10"),
    ("suppliers", "s", "ps.supplier_id = s.supplier_id", "s.country = 'BR'"),
]


def consulta_cadeia(k):
    """Consulta com as k primeiras tabelas da CADEIA, no mesmo formato de CONSULTAS."""
    tabs = CADEIA[:k]
    return {"id": f"C{k}", "descricao": f"Cadeia de {k} tabelas", "select": "u.email",
            "tabelas": [(t, a) for t, a, _, _ in tabs], "juncoes": [j for _, _, j, _ in tabs if j],
            "filtros": [f for _, _, _, f in tabs]}


def _aliases(cond):
    import re
    return set(re.findall(r"\b([a-z]+)\.", cond))


def sql(c, forma):
    """Texto SQL da consulta c na forma 'join' ou 'virgulas'."""
    gb = f" GROUP BY {c['group_by']}" if c.get("group_by") else ""
    if forma == "virgulas":
        frm = ", ".join(f"{t} {a}" for t, a in c["tabelas"])
        return f"SELECT {c['select']} FROM {frm} WHERE " + " AND ".join(c["juncoes"] + c["filtros"]) + gb
    if forma != "join":
        raise ValueError(forma)
    (t0, a0), resto = c["tabelas"][0], c["tabelas"][1:]
    vistos, pend, partes = {a0}, list(c["juncoes"]), [f"{t0} {a0}"]
    for t, a in resto:
        vistos.add(a)
        on = [j for j in pend if _aliases(j) <= vistos]
        if not on:
            raise ValueError(f"{c['id']}: {a} não se liga às tabelas anteriores")
        pend = [j for j in pend if j not in on]
        partes.append(f"JOIN {t} {a} ON " + " AND ".join(on))
    if pend:
        raise ValueError(f"{c['id']}: junções sem uso: {pend}")
    return f"SELECT {c['select']} FROM " + " ".join(partes) + " WHERE " + " AND ".join(c["filtros"]) + gb


FORMAS = ("join", "virgulas")

# ── Consultas extras, usadas só na validação das regras (bancos aleatórios) ─────────────────
# Cobrem construções que as consultas de referência não usam: junções externas, operações
# de conjunto, subconsultas, DISTINCT, ORDER BY e HAVING.
EXTRAS_REGRAS = [
    "SELECT u.full_name, o.order_id FROM users u LEFT JOIN orders o ON u.user_id = o.user_id WHERE u.status = 'banned'",
    "SELECT pr.name, r.rating FROM reviews r RIGHT JOIN products pr ON r.product_id = pr.product_id WHERE pr.is_active = FALSE",
    "SELECT s.company_name, ps.product_id FROM suppliers s FULL JOIN product_suppliers ps ON s.supplier_id = ps.supplier_id",
    "SELECT * FROM (SELECT user_id FROM reviews UNION SELECT user_id FROM wishlists) AS x WHERE x.user_id < 100",
    "SELECT * FROM (SELECT user_id FROM orders INTERSECT SELECT user_id FROM reviews) AS x WHERE x.user_id < 100",
    "SELECT * FROM (SELECT user_id FROM users EXCEPT SELECT user_id FROM orders) AS x WHERE x.user_id < 100",
    "SELECT u.email FROM users u WHERE u.status = 'active' AND EXISTS "
    "(SELECT * FROM orders o WHERE o.user_id = u.user_id AND o.status = 'refunded')",
    "SELECT u.email FROM users u WHERE u.user_id NOT IN (SELECT user_id FROM orders) AND u.status = 'pending'",
    "SELECT DISTINCT c.name FROM categories c, products pr WHERE c.category_id = pr.category_id AND pr.base_price > 4000 ORDER BY c.name",
    "SELECT o.status, COUNT(*) AS n FROM orders o JOIN payments p ON p.order_id = o.order_id "
    "WHERE p.method = 'boleto' GROUP BY o.status HAVING o.status <> 'pending' AND COUNT(*) > 10",
    "SELECT t.full_name FROM (SELECT full_name, status, created_at FROM users) AS t WHERE t.status = 'banned'",
]

# ── Consultas usadas na etapa de parâmetros ──────────────────────────────────────────────
# Uma consulta de referência e uma cadeia, ambas na forma com vírgulas (a mais difícil:
# a expressão inicial tem só produtos cartesianos).
CONSULTAS_PARAMETROS = [("Q3", "virgulas"), ("C6", "virgulas")]


def por_id(ident):
    """Devolve a consulta pelo id ("Q3", "C6"...)."""
    if ident.startswith("C") and ident[1:].isdigit():
        return consulta_cadeia(int(ident[1:]))
    for c in CONSULTAS:
        if c["id"] == ident:
            return c
    raise KeyError(ident)
